# literary-translator

Desktop app that translates English novels into literary Modern Standard Arabic
(fusha) with a **local** LLM served by Ollama. Fully offline. Targets Linux and
Windows 10/11.

## Architecture

```
app/  (Tauri 2 + React + TS)  ──HTTP 127.0.0.1:<port>─▶  engine/ (Python 3.12, FastAPI)
                                                             │
                                                             ├─▶ Ollama http://localhost:11434
                                                             │     chat: gemma3:12b (default)   embeddings: bge-m3
                                                             └─▶ SQLite, one file per user
                                                                   (platformdirs user data dir / library.db)
```

`engine/src/engine/`:

| Module | Role |
|---|---|
| `config.py` | `Settings.load()`: built-in defaults < `settings.json` < env (`LT_MODEL`, `LT_NUM_CTX`, `LT_OLLAMA_URL`, `LT_DB_PATH`, `LT_SETTINGS`) < CLI flags |
| `translator/ollama_client.py` | async httpx client for `/api/chat`; streaming, `think: false`, `num_ctx` 8192; raises `OllamaNotRunningError` / `ModelNotFoundError`; **rejects non-localhost URLs** |
| `translator/segmenter.py` | chapter → paragraphs (blank-line split, hard wraps unwrapped); a first line like `Chapter 1: …` / `Prologue` becomes a `heading` segment (and the default chapter title); dialogue/narration tag; `is_translatable` (no letters → scene break); batching under a token budget (~4 chars/token) and a max paragraphs per batch |
| `translator/prompts.py` | Arabic system prompt, glossary/style-rule injection, `[[n]]` paragraph markers + reply parser |
| `translator/postprocess.py` | pure clean-up applied to every translation, in order: decode HTML entities; "…"/“…” → «…»; drop empty `«»` and a dangling trailing `«`; bracketed source `[…]` keeps `[…]` (replacing a « » wrapper); dialogue with no « » gets wrapped |
| `pipeline.py` | `translate_segments` (DB-free core) + `translate_chapter` (saves each segment the moment it is parsed). Yields `Progress` events. Failure policy below |
| `compare.py` | `engine compare`: runs models × batch sizes through the same core, renders a Markdown report; never writes to the DB |
| `db.py` | stdlib `sqlite3`; plain-SQL `MIGRATIONS` list, version in `PRAGMA user_version` |
| `fileio/` | TXT (utf-8-sig, cp1252 fallback) and DOCX import. Not called `io` (stdlib clash) |
| `importing.py` | import one or more files (TXT, DOCX, PNG, and JPG/WebP converted to PNG by the app) as one chapter or one chapter per file, natural filename order, page images in `chapter_sources`; yields progress events (API stream and CLI) |
| `fileio/png.py` | stdlib-only PNG reader/writer used to cut images into horizontal strips (whole rows copied, pixel format untouched; interlaced PNGs rejected) |
| `ocr.py` | PNG → text with the local vision model (`vision_model`, default gemma3:12b). Tall images are tiled, transcribed per tile and merged (details below) |
| `cli.py` | `engine` console script (argparse) |
| `api.py` | FastAPI `create_app()` factory |
| `memory/store.py` | per-novel memory storage: characters, glossary, phrasebook, style rules, chapter summaries (see "Novel memory") |
| `memory/matching.py`, `memory/context.py` | find entries in a batch's English source; build the compact Arabic context block under a token budget |
| `memory/consistency.py` | check approved Arabic forms in the output (Arabic prefixes/suffixes tolerated) |
| `memory/gender.py` | heuristic gender-agreement check in narration (word before a character's name) |
| `memory/extract.py`, `memory/summary.py`, `memory/postchapter.py` | suggestions of new names/terms, chapter summaries, run after a chapter completes |
| `memory/rename.py` | a changed name/term form applied to existing translations (preview, then rewrite with revisions) |
| `memory/csvio.py`, `api_memory.py` | CSV import/export; REST endpoints for the memory |
| `memory/learning.py` | Phase 5: edit pairs from the revisions, edit rate per chapter, Arabic word diff, learned suggestions |
| `memory/examples.py` | Phase 5: bge-m3 embeddings of approved sources (CPU), example search |
| `api_learning.py`, `cli_learning.py` | Phase 5: stats / learned / embed endpoints and the after-approval `Learner`; `embed`, `stats`, `learn` commands |
| `export/` | Phase 6: `collect` (DB → format-independent `Book`), writers `txt.py`, `word.py` (DOCX, RTL), `epub.py` (EPUB 3 with stdlib `zipfile`); `fonts/` holds Amiri WOFF subsets (OFL) embedded in EPUBs |
| `search.py` | Phase 6: FTS5 search, Arabic folding (`fold_ar`, registered in SQLite as `lt_fold_ar`), highlight ranges |
| `serve.py`, `logs.py`, `local_only.py`, `version.py`, `jobs.py` | Phase 7: sidecar mode, log files, refusing other sites, the version, busy state |
| `ollama_admin.py`, `backup.py`, `api_system.py`, `memory/seeds.py` | Phase 7: model manager, backups/restore/export, their endpoints, seeds |
| `ollama_install.py` | Windows: download, verify and run Ollama's official installer from the wizard (the only non-local request; see Rules) |
| `align.py`, `api_align.py` | a chapter added with the user's own translation: their paragraphs aligned with the English (using the machine drafts) and approved, for learning |
| `translation_jobs.py` | chapter translations queued and run in the engine (one at a time), so they go on whatever screen is open |
| `api_export.py`, `cli_export.py` | Phase 6: export / export preview / search endpoints; `export`, `search` commands |

Segment kinds: `heading`, `dialogue`, `narration`.
Segment statuses: `pending → machine_draft → edited → approved`, plus `failed`
(translation error stored in `segments.error`). `translate` processes `pending`
and `failed` segments; `--retranslate` processes all. Re-translation only
overwrites `machine_text`; it never changes the status of human-edited or
approved segments. Every human edit (`save_final_text`) writes a `revisions` row.

Translation failure policy (`pipeline.py`):
- Segments without letters (`***`, `* * *`, `---`) are never sent to the model;
  they are copied to `machine_text` as-is.
- If a batch reply can't be split by its `[[n]]` markers, the batch is redone
  one paragraph at a time.
- A paragraph that still fails becomes `failed` (error stored) and the run
  continues. Only "Ollama unreachable" / "model missing" abort a run, and
  everything finished before that is already saved.

Image import (`ocr.py`), PNG only (JPEG/WebP: convert first; no Pillow):
- An image taller than `MAX_RATIO` (2.0) × width is cut into evenly spaced tiles of at
  most `TILE_RATIO` (0.75) × width rows that overlap by `OVERLAP` (10%). Smaller images are
  sent as-is. Tiles are wider than tall because gemma3 squeezes every image into
  896×896. Measured on an 18 px screenshot with gemma3:4b, by tile height/width:
  2.0 → 0.77 similarity, and the model looped; 1.0 → 0.969; 0.8 → 0.991; 0.6 → 1.000.
- Merging aligns tile N's last lines with tile N+1's first lines. It looks only at
  non-blank lines, because models are inconsistent about blank lines. It uses fuzzy
  matching (difflib), allows up to 30% misread lines in the overlap, and skips a
  partial line at either cut edge. The overlap may not span more lines than the
  shared pixel band allows. Each duplicated line is kept from the tile where it lies
  farther from the cut.
- OCR runs at temperature 0, with `num_predict` capped at 4096 so a looping model stops.

To change the schema, **append** a migration to `db.MIGRATIONS`. Never edit an
existing one. Before migrating an existing database file, `db.connect` copies it to
`<name>.bak-v<old version>-<timestamp>` next to it. Each migration takes the write lock
and checks the version again (two engines may open a library at once); a library from a
newer version raises `DatabaseTooNewError`.

## Novel memory (Phase 3)

Goal: consistent names, terms, gender and expressions across hundreds of chapters,
with strict isolation between novels and a small context (8B–12B models, 4–8K ctx).

- **Scope.** Characters and glossary belong to one project. Phrasebook and style rules
  are global (`project_id NULL`) or per project; a project phrase overrides a global one
  with the same English phrase. Every query filters by project id, and API URLs only
  reach entries of their own project (`/projects/{id}/memory/...`) or the global scope
  (`/memory/global/...`).
- **Status.** `approved` entries are injected and checked. `suggested` entries are the
  extractor's proposals and are never auto-approved. `rejected` entries are kept so
  they are not proposed again.
- **Matching** (English source): whole words, flexible spaces, plural and possessive
  forms (`Sunny's`, `Awakeneds`). Glossary terms are case-insensitive unless
  `case_sensitive`. Characters have no flag: capitalised names and aliases match
  case-sensitively (`Sunny` ≠ "sunny day", `Rain` ≠ "the rain"), lower-case aliases
  (`the old policeman`) don't. Phrasebook entries match their listed `variants`.
- **Context block** per batch (`memory/context.py`, default 800 tokens,
  `context_budget`): characters found (with a gender instruction and the aliases
  found), terms, phrasebook hits, style rules, and the previous chapter's summary.
  When over budget, items are dropped in this order: summary, then phrases, then the
  least frequent terms. Characters and style rules are never dropped.
  `engine context <chapter> --batch N` prints the block exactly.
- **Consistency check** after each batch: every approved name/alias/term found in a
  segment's source must appear in its approved Arabic form. The check is about word
  choice, not grammar. It allows prefixes و ف ب ك ل (and ل+ال → لل), the article or
  none, plural/feminine endings (ة → ات/ت), pronoun suffixes, tanween alef and
  diacritics. Different words never pass (الشرطي القديم ≠ الشرطي العجوز). A match inside
  a longer entry's match is ignored ("Spell" in "Nightmare Spell"). If a form is
  missing, that segment is retried once with a reminder; the version missing fewer
  forms is kept and the rest is stored in `segments.glossary_warning` (shown in
  events, `engine show`, compare reports and the API). Glossary entries may list
  `aliases`: other accepted Arabic forms such as broken plurals (كابوس → كوابيس).
- **Gender check** (`memory/gender.py`): runs on narration segments only, with «…»
  removed. It looks at the word directly before a character's Arabic name or alias.
  For a male character, a feminine form is an error: كانت/بدأت/أصبحت/ظلت/صارت/باتت, or
  a verb in ـت (also with an object pronoun, «أعطته ساني»). Nouns such as صوت/أخت,
  plurals in ـات and masculine verbs whose root ends in ت (التفت) are excluded. For a
  female character, a masculine auxiliary or common narrative verb is an error. A hit
  shares the segment's single retry with the name/term check; what remains goes to
  `segments.gender_warning`. Character lines in the context block carry the rule with
  a corrected example (✗ نظرت ساني ✓ نظر ساني). A phrasebook note "adapt gender to
  subject" makes the block say the Arabic is masculine and must agree with the subject.
- **After a chapter completes**, `translate` asks the model once (JSON mode) to type
  and render new capitalised names/terms as suggestions, and writes a ≤120-word Arabic
  summary used as context for the next chapter (`--no-extract`, `--no-summary`).
- **Changing an approved form** (`memory/rename.py`): after editing a character's name/alias
  or a term's Arabic in the Novel memory page, the app asks whether to rewrite the novel's
  existing translations (`POST /projects/{id}/memory/rename/preview` → counts + 3 examples,
  then `POST …/memory/rename` with `{"old", "new"}`). Matching is on folded text (diacritics
  ignored), whole words, with clitics و ف ب ك ل kept, the article kept and لل handled. The
  displayed text is rewritten (final text if any, else the machine draft); statuses don't
  change; each paragraph gets a revision ("user", or "model" with model `memory-rename` for
  drafts). A paragraph edited between preview and apply is skipped. Visible chapters only.
- **Seeds.** `engine/seeds/style_rules.csv` (global style rules) and
  `engine/seeds/phrasebook.csv` are loaded with `engine seed`, which never overwrites
  an existing global scope without `--force`.

Schema changes for the memory are migration 3. It only ALTERs and CREATEs; allowed
values are enforced by triggers.

## Learning from edits (Phase 5)

The revisions table is the source of truth; migration 8 adds `segment_embeddings` and
`learned_suggestions`.

- **Edit pairs** (`learning.edit_pairs`): for each approved, visible segment, the machine
  draft the user started from (replayed from the revisions: a chapter re-translation
  that left a human text on screen doesn't count) → the approved text, plus the source.
  Pairs with an empty machine text are dropped; unchanged ones are kept for statistics.
- **Statistics** (`engine stats -p`, `GET /projects/{id}/stats`, chart on the project
  page): per chapter, edit rate = character Levenshtein distance / machine text length,
  and the share approved unchanged. A falling line means learning works.
- **Learned suggestions** (`engine learn -p`, Novel memory "Learned" tab, "تعلّمتُ من
  تعديلك" card in the editor): word diff of machine vs final (diacritics and
  punctuation ignored, shared clitics و ف ب ك ل ال stripped, ≤4 words, replacements
  only). A substitution in ≥3 approved segments becomes a suggestion: an approved term
  that keeps being replaced → glossary correction of that term; an English 1–3-word
  n-gram shared by every source (rarest in the project) → glossary if capitalised, else
  phrasebook; otherwise a style rule «اكتب X بدلًا من Y». Never auto-approved; rejected
  ones are never proposed again; ones the approved memory already contains are skipped.
  `engine approve l<id>` / `reject l<id>`, or the UI (kind/English/Arabic editable).
- **Examples**: approved sources are embedded with `embed_model` (bge-m3) via
  `/api/embed` with `num_gpu: 0`, so the translation model keeps the GPU. Measured on
  this machine: 16–21 paragraphs/s, 32 ms per query, 13 s cold load. Incremental (by
  model + sha1 of the source), after each approval (background `Learner`) and with
  `engine embed [-p]`. Search is pure-Python cosine (vectors stored normalised; 0.2 s
  for 17k vectors); above 20k vectors, ask before adding sqlite-vec. Up to 3 examples per
  batch, similarity ≥ `example_threshold` (0.75: 99% of unrelated paragraph pairs score
  below 0.71), same novel first, never the segment itself, sources ≤ 600 chars. In the
  context block they come after the style rules and are dropped after the summary and
  before phrases/terms. If embedding fails, the run continues without examples.
  `engine translate --no-examples` turns them off.
- **Updates of approved entries** (migration 9): a substitution inside an approved
  character name/alias or term form whose English occurs in at least half of the edits'
  sources («الشرطي العجوز» with «العجوز» → «الكهل») becomes kind `update`, not a new entry
  (the consistency check would undo a new entry). It stores the target (`target_kind`,
  `target_id`, `target_en`, `target_old`, `target_new`). Approving rewrites that form;
  `keep_old` keeps the old one accepted: a glossary alias, or a character alias with the
  same English. Character forms sharing an English name/alias are alternatives in the
  consistency check (the first is approved and the only one shown to the model). Choosing
  another kind creates a new entry instead. CLI: `engine approve l<id> [--keep-old]`.
- **Chapters with the user's own translation** (migration 12, `chapter_references`): the
  user gives the English and their Arabic (`POST /projects/{id}/chapters/parallel`, source
  type `parallel`). The English is segmented and machine-translated as usual; the Arabic is
  split into paragraphs (blank lines, else one per line) and aligned by dynamic programming
  (`align.align`): steps 1→1, 1→2, 1→3, 2→1 (the closer segment gets it) and 1→0; cost =
  length ratio against the chapter's ratio + character-trigram Dice of draft vs. their text
  on folded Arabic, × the paragraphs taken, + a penalty for uneven steps; scene breaks match
  only scene breaks. Measured on a 20-paragraph chapter (gemma3:4b drafts vs. another model's
  translation, paragraphs merged, split and dropped): 20/20 with drafts, 13/20 without; all
  errors are in rows flagged `doubt`. `GET /chapters/{id}/alignment` recomputes from the
  current drafts; `POST` approves each row's text (a "user" revision, so draft → their text
  is an edit pair) and starts the `Learner`. Rows without a draft are approved too (examples
  only).
- **Experiment**: `engine compare <chapter> --with-examples --without-examples` on an
  approved chapter hides that chapter from retrieval and reports each run's edit rate
  against the approved text (per segment too). Without either flag, compare runs as
  `translate` would (with examples).

## Export and search (Phase 6)

- **Export** (`engine.export`): the whole novel or chapters `--from N --to M` (1-based,
  visible chapters) to TXT, DOCX or EPUB. Text = final text, else machine draft.
  *Reviewed* = approved or edited; the others follow `unreviewed`: `mark` (default:
  included with a «غير مُراجَع» marker), `plain`, `omit`. Untranslated paragraphs show a
  placeholder with `mark` and are left out otherwise. A leading heading segment is the
  chapter title (else `chapters.title`); scene breaks are kept as written; text is never
  rewritten (« », line breaks).
  - DOCX: `w:bidi` on every paragraph, the Normal/heading styles and the section; `w:rtl`,
    complex-script font (Amiri) and size on every run; children inserted in schema order
    (Word rejects other orders); justified/centered only (no left/right ambiguity).
  - EPUB 3 without ebooklib: `mimetype` stored first, `xml:lang="ar" dir="rtl"`
    everywhere, `page-progression-direction="rtl"`, nav + NCX, Amiri WOFF (Arabic + Latin
    subsets, 400/700) embedded, identifier = UUID5 of the project (stable across exports).
    Tests check the structure; `test_epubcheck` runs only if `epubcheck` is on PATH.
- **Search** (`engine.search`, migration 10): FTS5 tables `search_en` (source, unicode61,
  prefix queries) and `search_ar` (displayed translation folded by `lt_fold_ar`: no
  diacritics/tatweel, أ إ آ ٱ → ا, ؤ → و, ئ → ي, ى → ي, ة → ه; trigram, so «الشرطي» finds
  «والشرطي»). Triggers on `segments` keep them in sync, so **every connection must come
  from `db.connect`** (it registers `lt_fold_ar`), and a future rebuild of `segments` must
  recreate the triggers. Deleted rows are filtered at query time. The query language is
  detected (Arabic letter → translation); all words must match; "quotes" = phrase;
  Arabic terms under 3 letters fall back to LIKE.

## Packaged app (Phase 7)

- **Version:** only in `app/package.json` (`npm version X.Y.Z --no-git-tag-version`). Tauri
  reads it, the engine reads it (`engine.version`; frozen: a bundled `VERSION`). Cargo.toml
  and pyproject.toml say 0.0.0 on purpose.
- **Sidecar:** PyInstaller one-folder build (`engine/packaging/lt-engine.spec` →
  `engine/dist/lt-engine`), bundled as a Tauri *resource* folder: `externalBin` only takes
  single files, and the program needs `_internal/` beside it. `tauri.package.conf.json`
  adds the resource, so only packaging builds need the frozen engine.
- **Contract** (`engine/serve.py` ↔ `app/src-tauri/sidecar`): `serve --sidecar --port 0`
  binds a free port itself; JSON lines on stdout (`starting` with `log_dir`, `listening`
  with `port`); ready when `GET /health?engine_only=true` is 200 (plain `/health` is 503
  without Ollama); the engine exits when its stdin closes, so neither closing, crashing
  nor killing the app leaves it behind. On the way out, the sidecar engine unloads the
  models it uses from Ollama (`keep_alive: 0`, ≤1.5 s; other programs' models stay), so the
  graphics memory is freed at once. Ollama itself keeps running: on Linux it is a system
  service, and other programs may use it. `lt-sidecar` is a Tauri-free crate so its tests
  run on Windows too; `src/engine.rs` connects it to Tauri (`engine_status`,
  `restart_engine`, `open_logs_folder`).
- **UI start:** `config.ts` (`apiBase()`, the port can change) and `components/Boot`
  (splash, failure screen over the app). `tauri dev` starts `engine/.venv`'s engine itself
  (after `uv sync`) and stops it on close; `LT_ENGINE_BIN=<program>` picks another one, and
  `LT_ENGINE_BIN=external` (or no `.venv`) uses one you run yourself on port 8765.
- **Names:** productName is "Literary Translator" so the Windows install folder
  (`%LOCALAPPDATA%\Literary Translator`) isn't the data folder
  (`%LOCALAPPDATA%\literary-translator`). Never make them equal.
- **Logs:** platformdirs log folder, `engine.log`, rotating. No access log: URLs contain
  search words from the manuscript. Never log text.
- **Requests** with a foreign `Origin` or `Host` get 403 (`LocalOnly`).
- **Installing Ollama** (Windows only, `GET|POST|DELETE /ollama/install`): only when the
  user clicks "ثبّت Ollama تلقائيًا". `releases/latest` redirect → tag → that release's
  `sha256sum.txt` → `OllamaSetup.exe` (≈2 GB) into the platformdirs cache folder, resumed with
  HTTP Range. Run only if the sha256 matches **and** `Get-AuthenticodeSignature` says
  `Valid` with signer "Ollama Inc." (path passed in an env var, never in the PowerShell code);
  otherwise the file is deleted. Then `/SILENT` (Ollama installs per user and starts
  itself), streams set to DEVNULL so Ollama never holds the app↔engine pipes, wait ≤90 s for
  Ollama to answer, delete the file. Linux keeps the manual instructions (needs `sudo`).
- **Models:** `/ollama` (installed, required, loaded with GPU split), background downloads
  (`PullManager`), `PATCH /settings` applies live (`LiveSettings`) and is saved. **Ollama
  cloud models are refused everywhere** (`is_remote_model`): they look local but send the
  text away.
- **Backups** in `<data folder>/backups`: daily (last 7), manual, before-restore. Restore
  verifies and migrates a temporary copy first, saves the current library, and is
  refused while a translation or import runs (`Jobs`); the UI refuses while edits are
  unsaved. "Export all data" = zip of library, page images and memory CSVs; restoring
  accepts it.
- **First run:** `GET /setup` `needed` = wizard not done and no projects. Seeds are loaded
  by the wizard (`POST /setup/seed`), only into an empty global scope.
- **Build:** `npm run engine` then `NO_STRIP=1 npm run package` in `app/` (on Linux add
  `APPIMAGE_EXTRACT_AND_RUN=1` without FUSE). `engine/packaging/smoke.py` tests a frozen
  engine. `.github/workflows/release.yml` builds NSIS, deb and AppImage on tags `v*` into
  a draft release after a Windows install test; then follow `docs/windows-test.md`.
- **Updates** (`tauri-plugin-updater`, `components/AppUpdate.tsx`, `src-tauri/src/update.rs`):
  Settings → About → "التحقق من وجود تحديث", **only on click** (never automatic). It reads
  `releases/latest/download/latest.json` of this (public) repo. Updates are signed: the public
  key is in `tauri.conf.json`, the private key is the secret `TAURI_SIGNING_PRIVATE_KEY`
  (kept by the owner, outside the repo; never commit it). `createUpdaterArtifacts` is only in
  `tauri.package.conf.json`. The release workflow writes `.sig` files and
  `packaging/latest_json.py` → `latest.json` into the draft release; users get the update
  when that draft is published. Before
  installing: refused while a translation runs or edits are unsaved; the sidecar engine is
  stopped (`stop_engine_for_update`) so Windows can replace `lt-engine.exe`; then relaunch.
  Self-update works for the NSIS install and the AppImage; a `.deb` install (no `APPIMAGE`
  env) or a dev build only gets the download page.

## Running

Prerequisites: Ollama running, with `ollama pull gemma3:12b` and `ollama pull bge-m3` (examples).
SQLite must have FTS5 with the trigram tokenizer (3.34+; uv's Python ships 3.5x).

### Settings

`uv run engine settings` prints the settings file path and effective values. The file is
JSON, e.g. `{"model": "gemma3:12b", "num_ctx": 8192}` (keys: `model`, `num_ctx`,
`ollama_url`, `db_path`, `vision_model`, `context_budget`, `embed_model`, `example_threshold`,
`setup_done`; unknown keys are an error). Location: `~/.config/literary-translator/settings.json`
on Linux, `%LOCALAPPDATA%\literary-translator\settings.json` on Windows, or `$LT_SETTINGS`.
Precedence: CLI flag > environment variable > settings file > built-in default.
Tests never read the real file (autouse fixture in `tests/conftest.py`).
On Linux, `uv`/`cargo` live in `~/.local/bin` and `~/.cargo/bin`; make sure they are on `PATH`.

### Engine (same commands on Linux and Windows; run from `engine/`)

```
uv sync                                     # create .venv, install deps
uv run engine new-project "Pride and Prejudice"
uv run engine import 1 ch1.txt ch2.docx p1.png  # natural order; --mode chapter_per_file (default) | one_chapter; --title; --vision-model
uv run engine translate 1                   # streams tokens; --quiet, --retranslate, --batch-size N, --num-ctx N
uv run engine show 1                        # EN │ AR side by side
uv run engine compare 1 --models qwen3:8b gemma3:12b --batch-size 12 1 3 [--num-ctx 4096] [--start 0 --limit 20] [--out report.md]
                                            # Markdown report; DB untouched
uv run engine projects                      # list projects/chapters
uv run engine chapters list -p 1            # chapter table; chapters delete|restore <chapter_id>
uv run engine trash list -p 1               # trash; `engine trash purge [--days 30]`
uv run engine seed                          # load global style rules / phrasebook (once)
uv run engine context 1 --batch 2           # memory block a batch would get
uv run engine suggestions 1                 # review new names/terms of project 1
uv run engine approve c12 [--ar "..."] [--gender male]   /  engine reject g7
uv run engine summarize 1 [--show]
uv run engine glossary list|add|edit|delete|export|import -p 1 ...
uv run engine characters ... -p 1           # --alias "the old policeman=الشرطي العجوز"
uv run engine phrasebook ... --global | -p 1   (--effective to see the merge)
uv run engine style ... --global | -p 1
uv run engine embed -p 1                    # embed approved segments (CPU) for examples
uv run engine stats -p 1                    # edit rate per chapter
uv run engine learn -p 1 [--examples]       # suggestions learned from edits; approve l3 / reject l3
uv run engine compare 3 --with-examples --without-examples   # do examples help? (approved chapter)
uv run engine export -p 1 --format epub|docx|txt [--from 2 --to 5] [--out DIR|FILE] [--unreviewed mark|plain|omit]
uv run engine search -p 1 "old policeman"   # or Arabic: searches the translation
uv run engine serve --port 8765             # HTTP API on 127.0.0.1 (--sidecar: for the app)
```

Global options: `--db PATH`, `--model NAME`, `--ollama-url URL` (local only).
`uv run engine settings` shows the effective configuration.
Default DB location: `~/.local/share/literary-translator/library.db` on Linux,
`%LOCALAPPDATA%\literary-translator\library.db` on Windows.

On Windows, prefer Windows Terminal: the classic console renders Arabic poorly.
The CLI forces UTF-8 output itself.

### HTTP API

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | 200 if Ollama is up and the model is pulled, else 503 with `detail`; `?engine_only=true`: the engine answers |
| … | `/ollama…`, `/backups…`, `/data…`, `/setup…`, `/about`, `PATCH /settings` | packaged app, see `api_system.py` |
| POST | `/projects` | `{"title": ...}` |
| POST | `/chapters/import` | `{"project_id", "path", "title"?}`: a local file path (from the Tauri file dialog) |
| POST | `/chapters/{id}/translate` | `?retranslate=true` optional; streams NDJSON `Progress` events (`start`, `token`, `group`, `done`, or `error`). Stops if the client disconnects: the app uses `/translation` |
| POST | `/chapters/{id}/translation` | `?retranslate=true` optional; 202: queued in the engine (FIFO, one chapter at a time), independent of the client; 503 without Ollama |
| GET | `/translations` | queued, running and recent jobs: `state` (queued/running/done/failed/cancelled), `done`/`failed`/`total`, `remaining` positions, `error`, `memory` |
| DELETE | `/chapters/{id}/translation` | stop (saved segments stay) or unqueue; a finished job is cleared |
| GET | `/chapters/{id}` | chapter + segments (`has_image`) |
| POST | `/chapters/import-image` | `{"project_id", "file_name", "png_base64"}`: image converted to PNG by the app (JPG/WebP) |
| GET | `/chapters/{id}/image` | original image of a screenshot chapter (stored in `<data dir>/images`) |
| GET | `/projects`, `/projects/{id}/progress`, `/continue` | dashboard: progress per chapter, status new/active/paused, last human edit |
| PATCH | `/segments/{id}` | `{"final_text"?, "status"?}`; every change of text writes a revision |
| POST | `/segments/{id}/translate` | re-translate one segment with memory (replaces the displayed text; previous text kept in revisions) |
| GET | `/segments/{id}/revisions`, `/segments/{id}/context` | edit history; names/terms found, style rules, suggestions |
| GET | `/settings` | effective settings (`PATCH` changes the default models) |
| GET | `/projects/{id}/chapters` | chapter table: number, title, source_type, pages, counts by status, created_at, updated_at |
| POST | `/projects/{id}/chapters` | `{"title", "sections": [...]}`: typed chapter. Exactly one section with blank-line paragraphs goes through the segmenter; otherwise one segment per section |
| POST | `/projects/{id}/chapters/import` | `{"paths": [...], "images"?: [{"name", "png_base64"}], "mode": "one_chapter" \| "chapter_per_file", "title"?}`; streams NDJSON `file`, `page`, `chapter`, `error`, `done`. A failing file is reported and the others continue |
| GET | `/chapters/{id}/sources`, `/chapters/{id}/sources/{n}/image` | pages a chapter was imported from, and their images |
| DELETE | `/chapters/{id}` | move to the trash; `GET /projects/{id}/trash`, `POST /chapters/{id}/restore` |
| PATCH | `/projects/{id}` | `{"title"?, "original_title"?, "author"?}` |
| DELETE | `/projects/{id}` | move the project and its chapters to the trash; `GET /projects/trash`, `POST /projects/{id}/restore` |
| POST | `/chapters/{id}/segments` | `{"source_text", "after_segment_id" (null = top), "final_text"?}`: insert and renumber |
| DELETE | `/segments/{id}` | remove and renumber (revision `deleted`); `POST /segments/{id}/restore` undoes it |
| … | `/projects/{id}/memory/...`, `/memory/global/...` | novel memory (see `api_memory.py`; CSV `import`/`export` take a path) |
| POST | `/projects/{id}/chapters/parallel` | `{"english", "arabic", "title"?}`: a chapter with the user's own translation (then queue `/translation`) |
| GET/POST | `/chapters/{id}/alignment` | their paragraphs aligned with the segments (`parts`, `similarity`, `doubt`); POST `{"rows": [{"segment_id", "text"}]}` approves them |
| POST | `/files/text` | `{"path"}`: text of a TXT/DOCX file (for the form) |
| GET | `/projects/{id}/stats` | edit rate and unchanged share per chapter |
| GET/POST | `/projects/{id}/learned[?status=]`, `/learned/analyse`, `/learned/{lid}/approve` `{"kind"?, "en"?, "ar"?, "rule"?}`, `/learned/{lid}/reject` | learned suggestions with their examples |
| GET | `/segments/{id}/learned` | pending suggestions learned from this segment's edit |
| POST | `/projects/{id}/embed` | embed the project's approved segments now |
| POST | `/projects/{id}/learned/{lid}/approve` | also `{"keep_old": true}` for an `update` |
| POST | `/projects/{id}/export` | `{"format": "epub"\|"docx"\|"txt", "path" (absolute, from the save dialog), "first"?, "last"?, "unreviewed"?}`; returns counts |
| GET | `/projects/{id}/export/preview` | same query params; counts and default `file_name`, nothing written |
| GET | `/projects/{id}/search?q=&chapter_id=&limit=` | hits in reading order with `source_marks` / `translation_marks` ranges |

CORS allows only the Tauri origins (`http://localhost:1420`, `tauri://localhost`,
`http://tauri.localhost`). `GET /` redirects to `/docs`.

**Revisions are training data (Phase 5): never skip them.** Every change of a segment's
text writes a row: `before`, `after`, `source` (`user` | `model`), `model`, `created_at`.
Human edits are recorded when the text actually changes; machine drafts and one-segment
re-translations are recorded with the model name.

**Deleting never loses learning data (migrations 6–7, 11).**
- **Projects** (migration 11) go to the trash like chapters: `get_project`/`list_projects`
  hide them, so every project URL answers 404. Deleting one also trashes its visible
  chapters with the project's own `deleted_at` (milliseconds, unlike a chapter's whole
  seconds), so restoring brings back exactly those, and every chapter/segment query
  already skips them. A chapter can't be restored into a deleted project. Purged with the
  chapters after 30 days (`purged_at`); memory, segments and revisions stay.
- **Chapters** go to the trash (`deleted_at`) and disappear from every query: views,
  progress, translation, "continue", previous-chapter summary. After 30 days the trash
  is emptied on engine startup or with `engine trash purge`: `purged_at` is set, the
  chapter can't be restored, and its page images are deleted. Its segments and
  revisions stay.
- **Segments** are hidden (`deleted_at`) and leave the ordering: `position = -id`, with
  the old place kept in `deleted_position` for undo. The following segments are
  renumbered, and a revision with `action = "deleted"` records the source text
  (`source_snapshot`) and the translation. Restoring writes `action = "restored"`.
- Insert, delete and restore run under `BEGIN IMMEDIATE` (`db.write_transaction`), so
  concurrent edits keep positions unique and contiguous. Shifting goes through a
  negative range (`db._shift`).
- Any new query on chapters or segments must filter `deleted_at IS NULL`.

**Neighbour context.** Each translation request gets the paragraph before its batch
(source and current translation) and the paragraph after it (source), marked as context
only. Names found there also select memory entries. Translating a chapter never batches
across a gap in positions, so segments inserted far apart are translated separately.

### Tests and lint (from `engine/`)

```
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

Tests never need a GPU or a running Ollama. Ollama is faked with `httpx.MockTransport`
(see `tests/conftest.py::fake_ollama`).

### App (from `app/`)

```
npm install
npm run tauri dev       # dev window with hot reload; starts and stops engine/.venv's engine itself
npm run tauri build     # release bundle
npm run build           # type-check + build the frontend only (what CI runs)
```

The app is the Arabic RTL UI from the approved design (`مترجم أدبي — تصميم الواجهة.pdf`):
- `src/config.ts` is the only place that knows the engine URL (`apiBase()`).
- `src/api.ts` has typed API calls and the NDJSON stream reader.
- Pages (design screens 1–6):
  - `ProjectsPage`: the dashboard; a card opens `ProjectPage`. Each card has "تعديل" (title,
    original title, author) and "حذف" (inline confirm, undo toast); deleted projects are
    restored from "سلة المحذوفات" below the grid.
  - `ProjectPage`: chapter table with source, segments, status and date added; delete
    with inline confirm and an undo toast; trash dialog. Translation: a "ترجمة" button per
    untranslated chapter, checkboxes + "ترجمة الفصول المحددة", "ترجمة كل الفصول غير المترجمة",
    "إيقاف"; chapters are queued in table order and translated one after another.
  - `NewChapterPage`: tabs "type or paste sections", "upload files" (TXT, DOCX,
    images; one chapter or one per file; live progress) and "فصل مع ترجمتي (للتعلّم)"
    (English + the user's Arabic, pasted or from TXT/DOCX). "Add and start translating"
    opens the editor with `?translate=1`.
  - `AlignPage` (`/align/{p}/{c}`): waits for the machine drafts (or "align now"), shows
    English + draft | the user's Arabic per segment, flagged rows, ↑/↓ to move a paragraph
    to the neighbouring segment, "اعتماد ترجمتي". The editor links to it while pending.
  - `EditorPage`: chapter column + side panel, numbered sections, delete with undo,
    "إدراج مقطع هنا" opening `editor/NewSegmentCard`, original pages
    (`editor/SourcesModal`); also `SegmentRow`, `SidePanel`, `HistoryModal`.
  - `MemoryPage` (+ `memory/EntryForm`; tab "تعلّمتُ من تعديلاتك", `?tab=learned`; after an
    approved form changes, `RenameDialog` offers "تطبيق على كل الفصول" / "الترجمات القادمة فقط"), `SettingsPage` (models, data, about) and
    `SetupPage` (first-run wizard). `components/ModelManager` is shared by both.
  - `learning/LearnedCard` (memory tab and editor side panel), `learning/EditRateChart`
    (plain SVG on the project page; chapter 1 on the right). An `update` card shows the
    entry's old → new form and a "keep the old form accepted" checkbox.
  - `export/ExportDialog` (project page "تصدير"): format, chapter range, include unreviewed
    / show marker, exact counts from the preview endpoint, native save dialog.
  - `search/SearchResults`: search box on the project page and in the editor's chapter
    column; a hit opens `/editor/{p}/{c}?s=<segment>&q=<query>`. Deep links: project page
    `?q=` and `?export=1`.
  - Toasts: `components/Toast`.
- **Translation runs in the engine** (`lib/translations.tsx`): the editor starts it with
  `POST /chapters/{id}/translation` and follows `GET /translations` (polled every second
  while one runs); leaving the page never stops it. `useTranslationWatcher` (in `Layout`)
  refreshes the screens as segments arrive and shows a toast when a chapter is done. "Add
  and start translating" queues every imported chapter. Running chapters are animated:
  spinner chips, `TranslationPill` in the chapter table and on project cards, a sweeping
  band on segments waiting (`.seg.translating`); `prefers-reduced-motion` turns it off.
- **No data loss:** `lib/saveQueue.ts` applies edits optimistically and persists them in
  localStorage until PATCH succeeds. Network errors and 5xx retry every 3 s; the editor
  shows "غير محفوظ (n)" and an offline banner.
- **Imports:** native dialog (`@tauri-apps/plugin-dialog`) → path. JPG/WebP are read
  through the asset protocol (scope: those extensions only), drawn on a canvas and
  uploaded as PNG, so the engine still needs no image library.
- **Offline:** fonts are bundled with @fontsource (Amiri for Arabic text, IBM Plex Sans
  Arabic for the UI, Source Serif 4 for English). The CSP in `tauri.conf.json` allows
  only the app, Tauri IPC and the local engine. No CDN, ever.
- **Interface language** (`src/i18n.tsx`): Arabic (default, RTL) or English (LTR), switched in
  the sidebar, Settings → About and the first-run wizard; kept in localStorage `lt.lang`. Every
  UI string is written in place as `tr("عربي", "English")`, with no key catalogue; **new UI text
  needs both**. Labels in module-level constants must be functions or getters, because `tr()`
  runs at render time (switching remounts the screens under `LanguageRoot`). Dates use
  `locale()`. Only the interface changes: Arabic content stays RTL (`.seg .ar`, `.ar-text`,
  `dir="rtl"` on Arabic textareas; see "interface language" in `styles.css`), and CSS uses
  logical values (`start`/`end`, `inset-inline-*`). In English the editor puts the English
  source on the left.
- **Keyboard:** Up/Down select, Enter edit, Ctrl+Enter approve, Esc cancel edit.
- Dependencies allowed: react, react-router, @tanstack/react-query, @fontsource/*, Tauri
  API and the dialog, opener, updater and process plugins. Ask before adding others; no UI framework (plain CSS).

Linux needs the WebKitGTK dev packages (`libwebkit2gtk-4.1-dev`, `librsvg2-dev`,
`libayatana-appindicator3-dev`, `build-essential`). Windows needs the MSVC build tools and
WebView2, which ships with Windows 11.

**Linux gotcha: the VS Code snap terminal.** The snap leaks `GSETTINGS_SCHEMA_DIR`, `GTK_PATH`,
`GIO_MODULE_DIR` and similar variables. The app then crashes on launch with
`GLib-GIO-ERROR … xsettings does not contain a key named 'antialiasing'` or
`symbol lookup error … /snap/core20/…`. Run `tauri dev` from a normal terminal, or strip the
variables:

```
env -u GTK_PATH -u GTK_EXE_PREFIX -u GTK_IM_MODULE_FILE -u GSETTINGS_SCHEMA_DIR \
    -u GIO_MODULE_DIR -u GDK_PIXBUF_MODULE_FILE -u GDK_PIXBUF_MODULEDIR -u LOCPATH \
    XDG_DATA_DIRS="$XDG_DATA_DIRS_VSCODE_SNAP_ORIG" \
    XDG_CONFIG_DIRS="$XDG_CONFIG_DIRS_VSCODE_SNAP_ORIG" npm run tauri dev
```

CI (`.github/workflows/ci.yml`) runs engine lint and tests and the sidecar crate's tests
(`cargo test` in `app/src-tauri/sidecar`) on ubuntu-latest and windows-latest, and type-checks and builds the frontend on ubuntu-latest.

## Rules

- **Cross-platform:** use `pathlib` only. No hard-coded paths (use `platformdirs`). Always
  `encoding="utf-8"` when opening text files. No shell-specific commands in code. Line endings
  are LF (`.gitattributes`).
- **Privacy:** never send manuscript text anywhere except the local Ollama endpoint.
  `OllamaClient` enforces localhost, and the API binds to 127.0.0.1 only. Never add telemetry
  or remote calls. Two exceptions, both only after the user clicks, sending no text:
  `ollama_install.py` (GET requests to Ollama's GitHub releases) and the app updater
  (GET `latest.json` and the signed installer from this repo's GitHub releases).
- Keep modules small, typed and documented. Avoid premature abstractions.
- **Dependencies:** ask before adding any. The current set is fastapi, uvicorn, httpx, pydantic,
  python-docx and platformdirs, plus pytest and ruff for dev and pyinstaller (group `package`).
  (`/chapters/import` takes a path rather than an upload so that `python-multipart` isn't needed.)
- Run `uv run pytest` and `uv run ruff check .` after every change.
- Prompts are in Arabic. Dialogue uses « ». Proper names are transliterated consistently.
