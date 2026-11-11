import { useState } from "react";
import { useNavigate } from "react-router";
import type { ProjectSummary } from "../api";
import Modal from "./Modal";

/** Dashboard "استيراد فصول": choose the novel, then add files on its new-chapter page. */
export default function ImportDialog({
  projects,
  onClose,
}: {
  projects: ProjectSummary[];
  onClose: () => void;
}) {
  const [projectId, setProjectId] = useState<number | undefined>(projects[0]?.id);
  const navigate = useNavigate();
  return (
    <Modal title="استيراد فصول" onClose={onClose}>
      <div className="field">
        <label>إلى أي رواية؟</label>
        <select value={projectId} onChange={(e) => setProjectId(Number(e.target.value))}>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.title}
            </option>
          ))}
        </select>
      </div>
      <div className="buttons">
        <button
          className="btn primary"
          disabled={!projectId}
          onClick={() => navigate(`/projects/${projectId}/chapters/new?tab=files`)}
        >
          متابعة
        </button>
        <button className="btn" onClick={onClose}>
          إلغاء
        </button>
      </div>
    </Modal>
  );
}
