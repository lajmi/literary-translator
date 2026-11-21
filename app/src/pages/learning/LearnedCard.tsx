import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { post, type Learned } from "../../api";

const KIND: Record<Learned["kind"], string> = {
  glossary: "مصطلح",
  phrasebook: "تعبير",
  style: "قاعدة أسلوب",
};

function times(n: number): string {
  if (n === 1) return "مرة واحدة";
  if (n === 2) return "مرتين";
  if (n <= 10) return `${n} مرات`;
  return `${n} مرة`;
}

/** Invalidate everything a learned suggestion's approval can change. */
export function useLearnedRefresh(projectId: number) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ["learned"] });
    qc.invalidateQueries({ queryKey: ["memory", projectId] });
    qc.invalidateQueries({ queryKey: ["highlights", projectId] });
    qc.invalidateQueries({ queryKey: ["context"] });
  };
}

/** One substitution learned from the user's edits: «machine» → «final», with the
 * edits it came from. Approve (optionally corrected) adds it to the novel memory. */
export default function LearnedCard({
  item,
  compact,
  currentSegment,
}: {
  item: Learned;
  compact?: boolean;
  currentSegment?: number;
}) {
  const refresh = useLearnedRefresh(item.project_id);
  const [editing, setEditing] = useState(false);
  const [kind, setKind] = useState(item.kind);
  const [en, setEn] = useState(item.en ?? "");
  const [ar, setAr] = useState(item.final_ar);
  const [open, setOpen] = useState(false);
  const act = useMutation({
    mutationFn: (action: "approve" | "reject") =>
      post(
        `/projects/${item.project_id}/learned/${item.id}/${action}`,
        action === "approve" && editing ? { kind, en: en || null, ar } : {},
      ),
    onSuccess: refresh,
  });
  const others = item.examples.filter((e) => e.segment_id !== currentSegment);
  return (
    <div className="learned item">
      <div className="learned-sub">
        <span className="ar-display struck">{item.machine_ar}</span>
        <span className="muted">←</span>
        <strong className="ar-display">{item.final_ar}</strong>
      </div>
      <div className="muted" style={{ fontSize: 12.5 }}>
        <span className="pill">{KIND[item.kind]}</span>{" "}
        {item.en && <bdi className="en ltr">{item.en}</bdi>} · غيّرتَها {times(item.count)}
      </div>

      {editing && (
        <div className="learned-form">
          <select value={kind} onChange={(e) => setKind(e.target.value as Learned["kind"])}>
            {Object.entries(KIND).map(([k, label]) => (
              <option key={k} value={k}>{label}</option>
            ))}
          </select>
          {kind !== "style" && (
            <input className="ltr en" value={en} placeholder="English" onChange={(e) => setEn(e.target.value)} />
          )}
          <input value={ar} onChange={(e) => setAr(e.target.value)} />
        </div>
      )}

      {(!compact || open) && others.length > 0 && (
        <ul className="learned-examples">
          {others.slice(0, compact ? 2 : 5).map((e) => (
            <li key={e.segment_id}>
              <div className="en ltr">{e.source}</div>
              <div className="struck-line">{e.machine}</div>
              <div>{e.final}</div>
            </li>
          ))}
        </ul>
      )}
      {compact && others.length > 0 && (
        <button className="linklike inline" style={{ fontSize: 12.5 }} onClick={() => setOpen((v) => !v)}>
          {open ? "إخفاء الأمثلة" : "عرض الأمثلة"}
        </button>
      )}

      <div className="toolbar" style={{ marginTop: 8 }}>
        <button className="btn primary small" onClick={() => act.mutate("approve")} disabled={act.isPending}>
          اعتماد
        </button>
        <button className="btn small" onClick={() => setEditing((v) => !v)}>
          تعديل
        </button>
        <button className="btn small" onClick={() => act.mutate("reject")} disabled={act.isPending}>
          تجاهل
        </button>
      </div>
      {act.error && <div className="error-box">{act.error.message}</div>}
    </div>
  );
}
