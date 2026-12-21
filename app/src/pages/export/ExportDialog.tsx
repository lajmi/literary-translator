import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get, post, type ChapterRow, type ExportFormat, type ExportReport, type UnreviewedMode } from "../../api";
import Modal from "../../components/Modal";
import { chapters as chapterCount } from "../../lib/arabic";
import { inTauri, pickExportPath } from "../../lib/files";
import { tr } from "../../i18n";

const formats = (): { value: ExportFormat; label: string; hint: string }[] => [
  {
    value: "epub",
    label: "EPUB",
    hint: tr("كتاب إلكتروني، من اليمين إلى اليسار، بخط أميري مضمَّن", "E-book, right to left, with the Amiri font embedded"),
  },
  {
    value: "docx",
    label: "Word",
    hint: tr("مستند DOCX من اليمين إلى اليسار، للتحرير والطباعة", "Right-to-left DOCX document, for editing and printing"),
  },
  { value: "txt", label: tr("نص", "Text"), hint: tr("نص خام UTF-8، فقرة في كل سطر", "Plain UTF-8 text, one paragraph per line") },
];

function paragraphs(n: number): string {
  if (n === 1) return tr("فقرة واحدة", "1 paragraph");
  if (n === 2) return tr("فقرتان", "2 paragraphs");
  if (n <= 10) return tr(`${n} فقرات`, `${n} paragraphs`);
  return tr(`${n} فقرة`, `${n} paragraphs`);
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
  const FORMATS = formats();
  const option = (c: ChapterRow, i: number) => (
    <option key={c.id} value={i + 1}>
      {i + 1}. {c.title}
    </option>
  );

  return (
    <Modal title={tr("تصدير الرواية", "Export the novel")} onClose={onClose}>
      <div className="field">
        <label>{tr("الصيغة", "Format")}</label>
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
          <label>{tr("من الفصل", "From chapter")}</label>
          <select value={first} onChange={(e) => { const v = Number(e.target.value); setFirst(v); if (v > last) setLast(v); }}>
            {chapters.map(option)}
          </select>
        </div>
        <div className="field">
          <label>{tr("إلى الفصل", "To chapter")}</label>
          <select value={last} onChange={(e) => { const v = Number(e.target.value); setLast(v); if (v < first) setFirst(v); }}>
            {chapters.map(option)}
          </select>
        </div>
      </div>

      <label className="check">
        <input type="checkbox" checked={include} onChange={(e) => setInclude(e.target.checked)} />
        {tr(
          "تضمين الفقرات غير المراجَعة (الترجمة الآلية التي لم تعتمدها أو تعدّلها)",
          "Include unreviewed paragraphs (machine translation you haven’t approved or edited)",
        )}
      </label>
      {include && (
        <label className="check sub">
          <input type="checkbox" checked={marker} onChange={(e) => setMarker(e.target.checked)} />
          {tr("إظهار علامة «غير مُراجَع» عليها", "Mark them «غير مُراجَع» (unreviewed)")}
        </label>
      )}

      {p && (
        <div className="export-summary">
          {chapterCount(p.chapters)} · {paragraphs(p.paragraphs)}
          {p.unreviewed > 0 && (
            <>
              {" · "}
              {tr(`منها ${paragraphs(p.unreviewed)} غير مراجَعة`, `${paragraphs(p.unreviewed)} unreviewed`)}
              {unreviewed === "mark" ? tr(" (معلَّمة)", " (marked)") : ""}
            </>
          )}
          {p.omitted > 0 && <> · {tr(`تُحذف ${paragraphs(p.omitted)} غير مراجَعة`, `${paragraphs(p.omitted)} unreviewed left out`)}</>}
          {p.untranslated > 0 && (
            <>
              {" · "}
              {tr(`${paragraphs(p.untranslated)} لم تُترجم بعد`, `${paragraphs(p.untranslated)} not translated yet`)}
              {unreviewed === "mark" ? tr(" (يظهر مكانها تنبيه)", " (a notice shows in their place)") : tr(" (تُحذف)", " (left out)")}
            </>
          )}
        </div>
      )}
      {preview.error && <div className="error-box">{preview.error.message}</div>}

      {!inTauri() && (
        <div className="field" style={{ marginTop: 12 }}>
          <label>{tr("مسار الملف (خارج التطبيق لا تتوفر نافذة الحفظ)", "File path (the save dialog is only available in the app)")}</label>
          <input className="ltr" value={typedPath} placeholder={`/home/…/${p?.file_name ?? "novel." + format}`} onChange={(e) => setTypedPath(e.target.value)} />
        </div>
      )}
      {run.error && <div className="error-box">{run.error.message}</div>}

      <div className="buttons">
        <button className="btn primary" disabled={run.isPending || !p || (!inTauri() && !typedPath.trim())} onClick={() => run.mutate()}>
          {run.isPending ? tr("يُصدَّر…", "Exporting…") : tr("تصدير…", "Export…")}
        </button>
        <button className="btn" onClick={onClose}>
          {tr("إلغاء", "Cancel")}
        </button>
      </div>
    </Modal>
  );
}
