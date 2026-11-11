import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { post, postNdjson, type ImportEvent } from "../api";
import { PlusIcon, TrashIcon, UploadIcon } from "../components/Icons";
import { CHAPTER_EXTENSIONS, inTauri, pickFiles, toImportBody } from "../lib/files";
import { useProjects } from "./ProjectsPage";

type Tab = "text" | "files";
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
  const [tab, setTab] = useState<Tab>(search.get("tab") === "files" ? "files" : "text");
  const [title, setTitle] = useState("");
  const [sections, setSections] = useState<string[]>(["", ""]);
  const [paths, setPaths] = useState<string[]>([]);
  const [manualPath, setManualPath] = useState("");
  const [mode, setMode] = useState<Mode>("chapter_per_file");
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const filled = sections.filter((s) => s.trim()).length;
  const sortedPaths = [...paths].sort((a, b) => natural.compare(baseName(a), baseName(b)));
  const canSubmit =
    !busy && (tab === "text" ? title.trim() !== "" && filled > 0 : sortedPaths.length > 0);

  const finish = (chapterId: number | undefined, translate: boolean) => {
    qc.invalidateQueries({ queryKey: ["chapters", projectId] });
    qc.invalidateQueries({ queryKey: ["projects"] });
    if (chapterId && translate) navigate(`/editor/${projectId}/${chapterId}?translate=1`);
    else navigate(`/projects/${projectId}`);
  };

  const submit = async (translate: boolean) => {
    setBusy(true);
    setError(null);
    setLog([]);
    try {
      if (tab === "text") {
        const ch = await post<{ id: number }>(`/projects/${projectId}/chapters`, {
          title: title.trim(),
          sections,
        });
        finish(ch.id, translate);
        return;
      }
      const body = { ...(await toImportBody(sortedPaths)), mode, title: title.trim() || null };
      let first: number | undefined;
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
          first ??= ev.id;
          setLog((l) => [...l, `✓ ${ev.title} (${ev.segment_count} مقطعاً)`]);
        }
      });
      if (failures) {
        setError(`تعذّر استيراد ${failures} ملف؛ استُورد الباقي.`);
        setBusy(false);
        qc.invalidateQueries({ queryKey: ["chapters", projectId] });
        return;
      }
      finish(first, translate);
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
      </div>

      <div className="newchapter">
        <div className="card form-card">
          <div className="field">
            <label>عنوان الفصل{tab === "files" && " (اختياري)"}</label>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={tab === "files" ? "يُؤخذ من الملف إن تُرك فارغاً" : "الفصل 5"}
              style={{ fontWeight: 600 }}
            />
          </div>

          {tab === "text" ? (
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
                      placeholder="/path/to/file.pdf"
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
                <p className="muted">TXT أو DOCX أو PDF أو صور (PNG/JPG/WebP). تُرتَّب الملفات حسب أسمائها.</p>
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
              {busy ? "جارٍ الإضافة…" : "إضافة وبدء الترجمة"}
            </button>
            <button className="btn" disabled={!canSubmit} onClick={() => submit(false)}>
              إضافة فقط
            </button>
            <Link to={`/projects/${projectId}`} className="linklike muted">
              إلغاء
            </Link>
          </div>
        </div>

        <aside className="card aside-card">
          <h4>ماذا يحدث بعد الإضافة؟</h4>
          <p>النص المكتوب أو ملفات TXT وDOCX تُقسَّم إلى مقاطع مباشرة.</p>
          <p>
            ملف PDF فيه نص يُستخرج منه النص. أما PDF الممسوح ضوئياً والصور فيقرؤها نموذج الرؤية صفحةً صفحة.
          </p>
          <p>يمكنك مراجعة النص المستخرج وتصحيحه قبل الترجمة.</p>
        </aside>
      </div>
    </div>
  );
}
