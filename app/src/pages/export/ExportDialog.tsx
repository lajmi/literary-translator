import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get, post, type ChapterRow, type ExportFormat, type ExportReport, type UnreviewedMode } from "../../api";
import Modal from "../../components/Modal";
import { inTauri, pickExportPath } from "../../lib/files";

const FORMATS: { value: ExportFormat; label: string; hint: string }[] = [
  { value: "epub", label: "EPUB", hint: "كتاب إلكتروني، من اليمين إلى اليسار، بخط أميري مضمَّن" },
  { value: "docx", label: "Word", hint: "مستند DOCX من اليمين إلى اليسار، للتحرير والطباعة" },
  { value: "txt", label: "نص", hint: "نص خام UTF-8، فقرة في كل سطر" },
];

function paragraphs(n: number): string {
  if (n === 1) return "فقرة واحدة";
  if (n === 2) return "فقرتان";
  if (n <= 10) return `${n} فقرات`;
  return `${n} فقرة`;
}

/** Export the novel or a chapter range (project page). The engine writes the
 * file at the path chosen in the native save dialog. */
export default function ExportDialog({
  projectId,
  chapters,
  onClose,
  onDone,
}: {
  projectId: number;
  chapters: ChapterRow[];
  onClose: () => void;
  onDone: (report: ExportReport) => void;
}) {
  const [format, setFormat] = useState<ExportFormat>("epub");
  const [first, setFirst] = useState(1);
  const [last, setLast] = useState(chapters.length);
  const [include, setInclude] = useState(true);
  const [marker, setMarker] = useState(true);
  const [typedPath, setTypedPath] = useState("");
  const unreviewed: UnreviewedMode = !include ? "omit" : marker ? "mark" : "plain";
  const params = `format=${format}&first=${first}&last=${last}&unreviewed=${unreviewed}`;
  const preview = useQuery({
    queryKey: ["export-preview", projectId, params],
    queryFn: () => get<ExportReport>(`/projects/${projectId}/export/preview?${params}`),
    placeholderData: (prev) => prev,
  });
  const run = useMutation({
    mutationFn: async () => {
      const path = inTauri() ? await pickExportPath(preview.data?.file_name ?? `novel.${format}`, format) : typedPath.trim();
      if (!path) return null;
      return post<ExportReport>(`/projects/${projectId}/export`, { format, path, first, last, unreviewed });
    },
    onSuccess: (report) => report && onDone(report),
  });
  const p = preview.data;
  const option = (c: ChapterRow, i: number) => (
    <option key={c.id} value={i + 1}>
      {i + 1}. {c.title}
    </option>
  );

  return (
    <Modal title="تصدير الرواية" onClose={onClose}>
      <div className="field">
        <label>الصيغة</label>
        <div className="segmented">
          {FORMATS.map((f) => (
            <button key={f.value} className={format === f.value ? "on" : ""} onClick={() => setFormat(f.value)}>
              {f.label}
            </button>
          ))}
        </div>
        <span className="muted" style={{ fontSize: 12.5 }}>{FORMATS.find((f) => f.value === format)!.hint}</span>
      </div>

      <div className="field-row">
        <div className="field">
          <label>من الفصل</label>
          <select value={first} onChange={(e) => { const v = Number(e.target.value); setFirst(v); if (v > last) setLast(v); }}>
            {chapters.map(option)}
          </select>
        </div>
        <div className="field">
          <label>إلى الفصل</label>
          <select value={last} onChange={(e) => { const v = Number(e.target.value); setLast(v); if (v < first) setFirst(v); }}>
            {chapters.map(option)}
          </select>
        </div>
      </div>

      <label className="check">
        <input type="checkbox" checked={include} onChange={(e) => setInclude(e.target.checked)} />
        تضمين الفقرات غير المراجَعة (الترجمة الآلية التي لم تعتمدها أو تعدّلها)
      </label>
      {include && (
        <label className="check sub">
          <input type="checkbox" checked={marker} onChange={(e) => setMarker(e.target.checked)} />
          إظهار علامة «غير مُراجَع» عليها
        </label>
      )}

      {p && (
        <div className="export-summary">
          {p.chapters === 1 ? "فصل واحد" : `${p.chapters} فصول`} · {paragraphs(p.paragraphs)}
          {p.unreviewed > 0 && <> · منها {paragraphs(p.unreviewed)} غير مراجَعة{unreviewed === "mark" ? " (معلَّمة)" : ""}</>}
          {p.omitted > 0 && <> · تُحذف {paragraphs(p.omitted)} غير مراجَعة</>}
          {p.untranslated > 0 && (
            <> · {paragraphs(p.untranslated)} لم تُترجم بعد{unreviewed === "mark" ? " (يظهر مكانها تنبيه)" : " (تُحذف)"}</>
          )}
        </div>
      )}
      {preview.error && <div className="error-box">{preview.error.message}</div>}

      {!inTauri() && (
        <div className="field" style={{ marginTop: 12 }}>
          <label>مسار الملف (خارج التطبيق لا تتوفر نافذة الحفظ)</label>
          <input className="ltr" value={typedPath} placeholder={`/home/…/${p?.file_name ?? "novel." + format}`} onChange={(e) => setTypedPath(e.target.value)} />
        </div>
      )}
      {run.error && <div className="error-box">{run.error.message}</div>}

      <div className="buttons">
        <button className="btn primary" disabled={run.isPending || !p || (!inTauri() && !typedPath.trim())} onClick={() => run.mutate()}>
          {run.isPending ? "يُصدَّر…" : "تصدير…"}
        </button>
        <button className="btn" onClick={onClose}>
          إلغاء
        </button>
      </div>
    </Modal>
  );
}
