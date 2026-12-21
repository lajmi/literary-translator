import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { post, postNdjson, type ImportEvent } from "../api";
import { PlusIcon, TrashIcon, UploadIcon } from "../components/Icons";
import { CHAPTER_EXTENSIONS, inTauri, pickFile, pickFiles, toImportBody } from "../lib/files";
import { useProjects } from "./ProjectsPage";

type Tab = "text" | "files" | "mine";
type Mode = "one_chapter" | "chapter_per_file";

const natural = new Intl.Collator("en", { numeric: true, sensitivity: "base" });
const baseName = (p: string) => p.split(/[\\/]/).pop() ?? p;

/** Screen 5: add a chapter by typing/pasting sections, or from files. */
export default function NewChapterPage() {
  const projectId = Number(useParams().projectId);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const project = useProjects().data?.find((p) => p.id === projectId);
  const [search] = useSearchParams();
  const [tab, setTab] = useState<Tab>((["files", "mine"].includes(search.get("tab") ?? "") ? search.get("tab") : "text") as Tab);
  const [title, setTitle] = useState("");
  const [sections, setSections] = useState<string[]>(["", ""]);
  const [paths, setPaths] = useState<string[]>([]);
  const [manualPath, setManualPath] = useState("");
  const [mode, setMode] = useState<Mode>("chapter_per_file");
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [english, setEnglish] = useState("");
  const [arabic, setArabic] = useState("");

  const filled = sections.filter((s) => s.trim()).length;
  const sortedPaths = [...paths].sort((a, b) => natural.compare(baseName(a), baseName(b)));
  const canSubmit =
    !busy &&
    (tab === "text"
      ? title.trim() !== "" && filled > 0
      : tab === "mine"
        ? english.trim() !== "" && arabic.trim() !== ""
        : sortedPaths.length > 0);

  /** Fill one of the two texts of the "with my translation" tab from a TXT/DOCX file. */
  const fromFile = async (set: (text: string) => void) => {
    const path = await pickFile(["txt", "docx"], "TXT / DOCX");
    if (!path) return;
    try {
      set((await post<{ text: string }>("/files/text", { path })).text);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  /** Open the first new chapter; with ``translate``, queue every new chapter's
   * translation in the engine first (they are translated one after another, and go on
   * whatever page is open). */
  const finish = async (chapterIds: number[], translate: boolean) => {
    qc.invalidateQueries({ queryKey: ["chapters", projectId] });
    qc.invalidateQueries({ queryKey: ["projects"] });
    if (!chapterIds.length || !translate) return navigate(`/projects/${projectId}`);
    try {
      for (const id of chapterIds) await post(`/chapters/${id}/translation`);
    } catch (err) {
      setError(`أُضيفت الفصول، لكن تعذّر بدء الترجمة: ${(err as Error).message}`);
      setBusy(false);
      return;
    }
    qc.invalidateQueries({ queryKey: ["translations"] });
    navigate(`/editor/${projectId}/${chapterIds[0]}`);
  };

  const submit = async (translate: boolean) => {
    setBusy(true);
    setError(null);
    setLog([]);
    try {
      if (tab === "mine") {
        // the English is machine-translated as usual; the drafts guide the alignment
        const ch = await post<{ id: number }>(`/projects/${projectId}/chapters/parallel`, {
          title: title.trim() || null,
          english,
          arabic,
        });
        qc.invalidateQueries({ queryKey: ["chapters", projectId] });
        qc.invalidateQueries({ queryKey: ["projects"] });
        try {
          await post(`/chapters/${ch.id}/translation`);
          await qc.invalidateQueries({ queryKey: ["translations"] }); // the next page reads it
        } catch {
          // without Ollama the alignment still works, by lengths only
        }
        navigate(`/align/${projectId}/${ch.id}`);
        return;
      }
      if (tab === "text") {
        const ch = await post<{ id: number }>(`/projects/${projectId}/chapters`, {
          title: title.trim(),
          sections,
        });
        await finish([ch.id], translate);
        return;
      }
      const body = { ...(await toImportBody(sortedPaths)), mode, title: title.trim() || null };
      const added: number[] = [];
      let failures = 0;
      await postNdjson<ImportEvent>(`/projects/${projectId}/chapters/import`, body, (ev) => {
        if (ev.event === "file") setLog((l) => [...l, `(${ev.index}/${ev.total}) ${ev.name}`]);
        if (ev.event === "page")
          setLog((l) => [...l, `  صفحة ${ev.page}: ${ev.method === "ocr" ? "قراءة بنموذج الرؤية" : "نص مستخرج"}`]);
        if (ev.event === "error") {
          failures += 1;
          setLog((l) => [...l, `✗ ${ev.name}: ${ev.detail}`]);
        }
        if (ev.event === "chapter") {
          if (ev.id != null) added.push(ev.id);
          setLog((l) => [...l, `✓ ${ev.title} (${ev.segment_count} مقطعاً)`]);
        }
      });
      if (failures) {
        setError(`تعذّر استيراد ${failures} ملف؛ استُورد الباقي.`);
        setBusy(false);
        qc.invalidateQueries({ queryKey: ["chapters", projectId] });
        return;
      }
      await finish(added, translate);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="page">
      <nav className="crumbs">
        <Link to="/">المشاريع</Link> › <Link to={`/projects/${projectId}`}>{project?.title ?? "…"}</Link> ›{" "}
        <span>فصل جديد</span>
      </nav>
      <h1 style={{ margin: "14px 0 18px" }}>إضافة فصل جديد</h1>
      <div className="segmented">
        <button className={tab === "text" ? "on" : ""} onClick={() => setTab("text")}>
          كتابة النص أو لصقه
        </button>
        <button className={tab === "files" ? "on" : ""} onClick={() => setTab("files")}>
          رفع ملفات
        </button>
        <button className={tab === "mine" ? "on" : ""} onClick={() => setTab("mine")}>
          فصل مع ترجمتي (للتعلّم)
        </button>
      </div>

      <div className="newchapter">
        <div className="card form-card">
          <div className="field">
            <label>عنوان الفصل{tab !== "text" && " (اختياري)"}</label>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={tab === "text" ? "الفصل 5" : "يُؤخذ من النص إن تُرك فارغاً"}
              style={{ fontWeight: 600 }}
            />
          </div>

          {tab === "mine" ? (
            <>
              <p className="muted" style={{ marginTop: 0 }}>
                الصق الفصل الإنجليزي وترجمتك له. يترجم النموذج الفصل كالمعتاد، ثم نطابق فقرات ترجمتك مع
                الفقرات الإنجليزية لتراجعها وتعتمدها؛ فيتعلّم البرنامج من الفرق بين مسودته وترجمتك.
              </p>
              <div className="parallel-inputs">
                <div className="field">
                  <label>
                    النص الإنجليزي
                    {inTauri() && (
                      <button className="btn small ghost" onClick={() => fromFile(setEnglish)}>
                        <UploadIcon /> من ملف…
                      </button>
                    )}
                  </label>
                  <textarea
                    className="ltr en"
                    rows={16}
                    value={english}
                    placeholder="Chapter 1&#10;&#10;First paragraph…&#10;&#10;Second paragraph…"
                    onChange={(e) => setEnglish(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>
                    ترجمتك العربية
                    {inTauri() && (
                      <button className="btn small ghost" onClick={() => fromFile(setArabic)}>
                        <UploadIcon /> من ملف…
                      </button>
                    )}
                  </label>
                  <textarea
                    className="ar"
                    rows={16}
                    value={arabic}
                    placeholder="فقرة في كل سطر، أو فقرات يفصل بينها سطر فارغ"
                    onChange={(e) => setArabic(e.target.value)}
                  />
                </div>
              </div>
            </>
          ) : tab === "text" ? (
            <>
              <p className="muted" style={{ marginTop: 0 }}>
                أضف الفصل مقطعاً مقطعاً، أو الصق الفصل كاملاً في المقطع الأول وسنقسّمه إلى فقرات تلقائياً.
              </p>
              {sections.map((text, i) => (
                <div className="section-row" key={i}>
                  <span className="seg-num">{i + 1}</span>
                  <textarea
                    className="ltr en"
                    rows={3}
                    value={text}
                    placeholder={`Section ${i + 1} in English…`}
                    aria-label={`المقطع ${i + 1} بالإنجليزية`}
                    onChange={(e) => setSections((s) => s.map((x, j) => (j === i ? e.target.value : x)))}
                  />
                  <button
                    className="btn small icon-danger"
                    title="حذف المقطع"
                    disabled={sections.length === 1}
                    onClick={() => setSections((s) => s.filter((_, j) => j !== i))}
                  >
                    <TrashIcon />
                  </button>
                </div>
              ))}
              <button className="btn" onClick={() => setSections((s) => [...s, ""])}>
                <PlusIcon /> إضافة مقطع
              </button>
            </>
          ) : (
            <>
              <div className="toolbar" style={{ marginBottom: 12 }}>
                {inTauri() ? (
                  <button
                    className="btn"
                    onClick={async () => {
                      const picked = await pickFiles(CHAPTER_EXTENSIONS);
                      if (picked.length) setPaths((p) => [...new Set([...p, ...picked])]);
                    }}
                  >
                    <UploadIcon /> اختيار ملفات…
                  </button>
                ) : (
                  <>
                    <input
                      className="ltr"
                      style={{ flex: 1, border: "1px solid var(--border-strong)", borderRadius: 8, padding: "8px 10px" }}
                      placeholder="/path/to/chapter.txt"
                      value={manualPath}
                      onChange={(e) => setManualPath(e.target.value)}
                    />
                    <button
                      className="btn"
                      disabled={!manualPath.trim()}
                      onClick={() => (setPaths((p) => [...p, manualPath.trim()]), setManualPath(""))}
                    >
                      إضافة
                    </button>
                  </>
                )}
              </div>
              {sortedPaths.map((p, i) => (
                <div className="file-row" key={p}>
                  <span className="seg-num">{i + 1}</span>
                  <span className="ltr" style={{ flex: 1 }}>{baseName(p)}</span>
                  <button className="btn small ghost" title="إزالة" onClick={() => setPaths((x) => x.filter((y) => y !== p))}>
                    ×
                  </button>
                </div>
              ))}
              {!sortedPaths.length && (
                <p className="muted">TXT أو DOCX أو صور (PNG/JPG/WebP). تُرتَّب الملفات حسب أسمائها.</p>
              )}
              <div className="radios">
                <label>
                  <input type="radio" checked={mode === "chapter_per_file"} onChange={() => setMode("chapter_per_file")} />
                  فصل لكل ملف
                </label>
                <label>
                  <input type="radio" checked={mode === "one_chapter"} onChange={() => setMode("one_chapter")} />
                  كل الملفات فصل واحد (مثل صفحات فصل مصوَّرة)
                </label>
              </div>
              {log.length > 0 && <pre className="import-log">{log.join("\n")}</pre>}
            </>
          )}

          {error && <div className="error-box">{error}</div>}
          <div className="form-actions">
            <button className="btn primary" disabled={!canSubmit} onClick={() => submit(true)}>
              {busy ? "جارٍ الإضافة…" : tab === "mine" ? "إضافة ومطابقة الفقرات" : "إضافة وبدء الترجمة"}
            </button>
            {tab !== "mine" && (
              <button className="btn" disabled={!canSubmit} onClick={() => submit(false)}>
                إضافة فقط
              </button>
            )}
            <Link to={`/projects/${projectId}`} className="muted" style={{ textDecoration: "none" }}>
              إلغاء
            </Link>
          </div>
        </div>

        <aside className="card aside-card">
          <h4>ماذا يحدث بعد الإضافة؟</h4>
          <p>النص المكتوب أو ملفات TXT وDOCX تُقسَّم إلى مقاطع مباشرة.</p>
          <p>الصور (لقطات الشاشة أو صفحات مصوَّرة) يقرؤها نموذج الرؤية صورةً صورة.</p>
          <p>يمكنك مراجعة النص المستخرج وتصحيحه قبل الترجمة.</p>
        </aside>
      </div>
    </div>
  );
}
