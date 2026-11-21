import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { post, type Learned } from "../../api";

const KIND: Record<Learned["kind"], string> = {
  update: "تحديث المدخل",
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
  const isUpdate = item.kind === "update";
  const [kind, setKind] = useState(item.kind);
  const [en, setEn] = useState(isUpdate ? "" : (item.en ?? ""));
  const [ar, setAr] = useState(isUpdate ? (item.target_new ?? "") : item.final_ar);
  const [keepOld, setKeepOld] = useState(false);
  const [open, setOpen] = useState(false);
  const act = useMutation({
    mutationFn: (action: "approve" | "reject") => {
      if (action === "reject") return post(`/projects/${item.project_id}/learned/${item.id}/reject`);
      const body: Record<string, unknown> = { keep_old: kind === "update" && keepOld };
      if (editing) Object.assign(body, { kind, ar, en: kind === "update" ? null : en || null });
      return post(`/projects/${item.project_id}/learned/${item.id}/approve`, body);
    },
    onSuccess: refresh,
  });
  const others = item.examples.filter((e) => e.segment_id !== currentSegment);
  const kinds = Object.entries(KIND).filter(([k]) => isUpdate || k !== "update");
  const entryLabel = item.target_kind === "characters" ? "الشخصية" : "المصطلح";
  return (
    <div className="learned item">
      {isUpdate ? (
        <>
          <div className="learned-sub">
            <span className="ar-display struck">{item.target_old}</span>
            <span className="muted">←</span>
            <strong className="ar-display">{item.target_new}</strong>
          </div>
          <div className="muted" style={{ fontSize: 12.5 }}>
            <span className="pill amber">تحديث {entryLabel}</span> <bdi className="en ltr">{item.target_en}</bdi> ·
            غيّرتَ «{item.machine_ar}» إلى «{item.final_ar}» {times(item.count)}، والذاكرة المعتمدة تعيدها في كل
            ترجمة.
          </div>
          {kind === "update" && (
            <label className="check sub" style={{ marginTop: 6 }}>
              <input type="checkbox" checked={keepOld} onChange={(e) => setKeepOld(e.target.checked)} />
              إبقاء «{item.target_old}» صيغةً مقبولة أيضًا
            </label>
          )}
        </>
      ) : (
        <>
          <div className="learned-sub">
            <span className="ar-display struck">{item.machine_ar}</span>
            <span className="muted">←</span>
            <strong className="ar-display">{item.final_ar}</strong>
          </div>
          <div className="muted" style={{ fontSize: 12.5 }}>
            <span className="pill">{KIND[item.kind]}</span>{" "}
            {item.en && <bdi className="en ltr">{item.en}</bdi>} · غيّرتَها {times(item.count)}
          </div>
        </>
      )}

      {editing && (
        <div className="learned-form">
          <select
            value={kind}
            onChange={(e) => {
              const k = e.target.value as Learned["kind"];
              setKind(k);
              if (isUpdate) setAr(k === "update" ? (item.target_new ?? "") : item.final_ar);
            }}
          >
            {kinds.map(([k, label]) => (
              <option key={k} value={k}>{k !== "update" && isUpdate ? `مدخل جديد: ${label}` : label}</option>
            ))}
          </select>
          {kind !== "style" && kind !== "update" && (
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
