import { useQuery } from "@tanstack/react-query";
import { get, type Revision } from "../../api";
import Modal from "../../components/Modal";
import { timeOf } from "../../lib/arabic";
import { tr } from "../../i18n";

export function useRevisions(segmentId?: number) {
  return useQuery({
    queryKey: ["revisions", segmentId],
    queryFn: () => get<Revision[]>(`/segments/${segmentId}/revisions`),
    enabled: segmentId !== undefined,
  });
}

/** Edit history of one segment: every change, by the user or a model. */
export default function HistoryModal({ segmentId, onClose }: { segmentId: number; onClose: () => void }) {
  const revs = useRevisions(segmentId);
  return (
    <Modal title={tr("سجل التعديلات", "Edit history")} onClose={onClose} wide>
      {revs.isLoading && <p className="muted">…</p>}
      {revs.data?.length === 0 && <p className="muted">{tr("لا تعديلات بعد.", "No edits yet.")}</p>}
      {[...(revs.data ?? [])].reverse().map((r) => (
        <div key={r.id} className="rev">
          <div className="who">
            {r.source === "user" ? tr("أنت", "You") : <>{tr("النموذج", "Model")} <span className="ltr">{r.model ?? ""}</span></>} ·{" "}
            {timeOf(r.created_at)}
          </div>
          {r.before && <div className="before">{r.before}</div>}
          <div className="after">{r.after}</div>
        </div>
      ))}
      <div className="buttons">
        <button className="btn" onClick={onClose}>
          {tr("إغلاق", "Close")}
        </button>
      </div>
    </Modal>
  );
}
