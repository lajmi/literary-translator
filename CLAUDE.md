# literary-translator

Desktop app that translates English novels into literary Modern Standard Arabic
(fusha) with a **local** LLM served by Ollama. Fully offline. Targets Linux and
Windows 10/11.

## Architecture

```
app/  (Tauri 2 + React + TS)  ──HTTP 127.0.0.1:8765──▶  engine/ (Python 3.12, FastAPI)
                                                             │
                                                             ├─▶ Ollama http://localhost:11434
                                                             │     chat: gemma3:12b (default)   embeddings: bge-m3 (later)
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
| `fileio/png.py` | stdlib-only PNG reader/writer used to cut images into horizontal strips (whole rows copied, pixel format untouched; interlaced PNGs rejected) |
| `ocr.py` | PNG → text with the local vision model (`vision_model`, default gemma3:12b). Tall images are tiled, transcribed per tile and merged (details below) |
| `cli.py` | `engine` console script (argparse) |
| `api.py` | FastAPI `create_app()` factory |
| `memory/` | placeholder for translation memory (later phase) |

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
existing one.

## Running

Prerequisites: Ollama running, with `ollama pull gemma3:12b` (and `bge-m3` for later phases).

### Settings

`uv run engine settings` prints the settings file path and effective values. The file is
JSON, e.g. `{"model": "gemma3:12b", "num_ctx": 8192}` (keys: `model`, `num_ctx`,
`ollama_url`, `db_path`, `vision_model`; unknown keys are an error). Location: `~/.config/literary-translator/settings.json`
on Linux, `%LOCALAPPDATA%\literary-translator\settings.json` on Windows, or `$LT_SETTINGS`.
Precedence: CLI flag > environment variable > settings file > built-in default.
Tests never read the real file (autouse fixture in `tests/conftest.py`).
On Linux, `uv`/`cargo` live in `~/.local/bin` and `~/.cargo/bin`; make sure they are on `PATH`.

### Engine (same commands on Linux and Windows; run from `engine/`)

```
uv sync                                     # create .venv, install deps
uv run engine new-project "Pride and Prejudice"
uv run engine import 1 path/to/chapter1.txt # or .docx, or .png (read by the vision model; --vision-model)
uv run engine translate 1                   # streams tokens; --quiet, --retranslate, --batch-size N, --num-ctx N
uv run engine show 1                        # EN │ AR side by side
uv run engine compare 1 --models qwen3:8b gemma3:12b --batch-size 12 1 3 [--num-ctx 4096] [--start 0 --limit 20] [--out report.md]
                                            # Markdown report; DB untouched
uv run engine projects                      # list projects/chapters
uv run engine serve --port 8765             # HTTP API on 127.0.0.1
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
| GET | `/health` | 200 if Ollama is up and the model is pulled, else 503 with `detail` |
| POST | `/projects` | `{"title": ...}` |
| POST | `/chapters/import` | `{"project_id", "path", "title"?}`: a local file path (from the Tauri file dialog) |
| POST | `/chapters/{id}/translate` | `?retranslate=true` optional; streams NDJSON `Progress` events (`start`, `token`, `group`, `done`, or `error`) |
| GET | `/chapters/{id}` | chapter + segments |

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
npm run tauri dev       # dev window with hot reload
npm run tauri build     # release bundle
```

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

CI (`.github/workflows/ci.yml`) runs engine lint and tests on ubuntu-latest and windows-latest.

## Rules

- **Cross-platform:** use `pathlib` only. No hard-coded paths (use `platformdirs`). Always
  `encoding="utf-8"` when opening text files. No shell-specific commands in code. Line endings
  are LF (`.gitattributes`).
- **Privacy:** never send manuscript text anywhere except the local Ollama endpoint.
  `OllamaClient` enforces localhost, and the API binds to 127.0.0.1 only. Never add telemetry
  or remote calls.
- Keep modules small, typed and documented. Avoid premature abstractions.
- **Dependencies:** ask before adding any. The current set is fastapi, uvicorn, httpx, pydantic,
  python-docx and platformdirs, plus pytest and ruff for dev.
  (`/chapters/import` takes a path rather than an upload so that `python-multipart` isn't needed.)
- Run `uv run pytest` and `uv run ruff check .` after every change.
- Prompts are in Arabic. Dialogue uses « ». Proper names are transliterated consistently.
