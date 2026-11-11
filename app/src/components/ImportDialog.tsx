import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import type { ProjectSummary } from "../api";
import { CHAPTER_EXTENSIONS, importChapter, inTauri, pickFile } from "../lib/files";
import Modal from "./Modal";

/** Choose a project and a chapter file (TXT, DOCX, PNG, JPG, WebP) and import it. */
export default function ImportDialog({
  projects,
  initialProject,
  onClose,
}: {
  projects: ProjectSummary[];
  initialProject?: number;
  onClose: () => void;
}) {
  const [projectId, setProjectId] = useState<number | undefined>(initialProject ?? projects[0]?.id);
  const [path, setPath] = useState("");
  const qc = useQueryClient();
  const navigate = useNavigate();
  const mutation = useMutation({
    mutationFn: () => importChapter(projectId!, path.trim()),
    onSuccess: (ch) => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      onClose();
      navigate(`/editor/${ch.project_id}/${ch.id}`);
    },
  });
  const isImage = /\.(png|jpe?g|webp)$/i.test(path);

  return (
    <Modal title="استيراد فصل" onClose={onClose}>
      <div className="field">
        <label>المشروع</label>
        <select value={projectId} onChange={(e) => setProjectId(Number(e.target.value))}>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.title}
            </option>
          ))}
        </select>
      </div>
      <div className="field">
        <label>الملف (TXT أو DOCX أو صورة PNG/JPG/WebP)</label>
        <div className="toolbar">
          {inTauri() && (
            <button
              className="btn"
              onClick={async () => {
                const p = await pickFile(CHAPTER_EXTENSIONS, "فصول");
                if (p) setPath(p);
              }}
            >
              اختيار ملف…
            </button>
          )}
          <input
            className="ltr"
            style={{ flex: 1, border: "1px solid var(--border-strong)", borderRadius: 8, padding: "8px 10px" }}
            value={path}
            placeholder="/path/to/chapter.txt"
            onChange={(e) => setPath(e.target.value)}
          />
        </div>
      </div>
      {isImage && (
        <p className="muted">ستقرأ الصورةَ النموذجُ البصري المحلي؛ قد يستغرق ذلك دقيقة أو أكثر للصفحات الطويلة.</p>
      )}
      {mutation.error && <div className="error-box">{String(mutation.error.message)}</div>}
      <div className="buttons">
        <button
          className="btn primary"
          disabled={!projectId || !path.trim() || mutation.isPending}
          onClick={() => mutation.mutate()}
        >
          {mutation.isPending ? "جارٍ الاستيراد…" : "استيراد"}
        </button>
        <button className="btn" onClick={onClose}>
          إلغاء
        </button>
      </div>
    </Modal>
  );
}
