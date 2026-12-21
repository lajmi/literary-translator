import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { get, post, type ContextEntry, type Learned, type SegmentContext, type Suggestion } from "../../api";
import LearnedCard from "../learning/LearnedCard";
import { tr } from "../../i18n";

const TYPE: Record<string, { label: string; cls: string }> = {
  character: { get label() { return tr("شخصية", "Character"); }, cls: "blue" },
  place: { get label() { return tr("مكان", "Place"); }, cls: "plum" },
  term: { get label() { return tr("مصطلح", "Term"); }, cls: "" },
  title: { get label() { return tr("لقب", "Title"); }, cls: "" },
  item: { get label() { return tr("غرض", "Item"); }, cls: "" },
  other: { get label() { return tr("مصطلح", "Term"); }, cls: "" },
};

const typeOf = (e: ContextEntry | Suggestion) =>
  TYPE["category" in e && e.category ? e.category : e.type] ?? TYPE.term;

function Entity({ e }: { e: ContextEntry }) {
  const aliases = e.forms.filter((f) => f.en !== e.en).map((f) => f.en);
  const t = typeOf(e);
  return (
    <div className="entity">
      <div>
        <strong className="ar-display" style={{ fontSize: 17 }}>{e.ar}</strong>
        <div className="en ltr" style={{ textAlign: "right" }}>
          {aliases.length ? `${aliases.join(", ")} → ${e.en}` : e.en}
        </div>
      </div>
      <span className={`pill ${t.cls}`}>{t.label}</span>
    </div>
  );
}

function SuggestionItem({ s, projectId }: { s: Suggestion; projectId: number }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [ar, setAr] = useState(s.ar);
  const act = useMutation({
    mutationFn: (action: "approve" | "reject") =>
      post(`/projects/${projectId}/memory/suggestions/${s.sid}/${action}`, action === "approve" ? { ar } : {}),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["context"] });
      qc.invalidateQueries({ queryKey: ["memory"] });
      qc.invalidateQueries({ queryKey: ["highlights", projectId] });
    },
  });
  return (
    <div className="item">
      {editing ? (
        <input value={ar} onChange={(e) => setAr(e.target.value)} style={{ width: "100%", marginBottom: 6 }} autoFocus />
      ) : (
        <strong className="ar-display" style={{ fontSize: 17 }}>{s.ar}</strong>
      )}
      <div className="en ltr ui-start">
        {s.en} · {typeOf(s).label}
      </div>
      <div className="toolbar" style={{ marginTop: 8 }}>
        <button className="btn primary small" onClick={() => act.mutate("approve")} disabled={act.isPending}>
          {tr("اعتماد", "Approve")}
        </button>
        <button className="btn small" onClick={() => setEditing((v) => !v)}>
          {tr("تعديل", "Edit")}
        </button>
        <button className="btn small" onClick={() => act.mutate("reject")} disabled={act.isPending}>
          {tr("تجاهل", "Dismiss")}
        </button>
      </div>
    </div>
  );
}

export default function SidePanel({ segmentId, projectId }: { segmentId?: number; projectId: number }) {
  const ctx = useQuery({
    queryKey: ["context", segmentId],
    queryFn: () => get<SegmentContext>(`/segments/${segmentId}/context`),
    enabled: segmentId !== undefined,
  });
  const learned = useQuery({
    queryKey: ["learned", "segment", segmentId],
    queryFn: () => get<Learned[]>(`/segments/${segmentId}/learned`),
    enabled: segmentId !== undefined,
  });
  if (segmentId === undefined) return <aside className="side muted">{tr("اختر مقطعاً.", "Select a section.")}</aside>;
  const data = ctx.data;
  return (
    <aside className="side">
      <h4>{tr("في هذا المقطع", "In this section")}</h4>
      {data?.entries.length ? (
        data.entries.map((e) => <Entity key={`${e.type}${e.id}`} e={e} />)
      ) : (
        <p className="muted" style={{ fontSize: 13 }}>
          {tr("لا أسماء ولا مصطلحات معتمدة في هذا المقطع.", "No approved names or terms in this section.")}
        </p>
      )}

      {!!learned.data?.length && (
        <div className="suggest learned-box">
          <h4>{tr("تعلّمتُ من تعديلك", "Learned from your edit")}</h4>
          <p className="muted" style={{ fontSize: 12.5, marginTop: -6 }}>
            {tr(
              "غيّرتَ هذا في عدة مقاطع معتمدة. اعتمده ليُطبَّق في الفصول القادمة.",
              "You changed this in several approved sections. Approve it to apply it in the next chapters.",
            )}
          </p>
          {learned.data.map((item) => (
            <LearnedCard key={item.id} item={item} compact currentSegment={segmentId} />
          ))}
          <Link to={`/memory/${projectId}?tab=learned`} style={{ fontSize: 12.5 }}>
            {tr("كل ما تعلّمته من تعديلاتك", "Everything learned from your edits")}
          </Link>
        </div>
      )}

      {!!data?.suggestions.length && (
        <div className="suggest">
          <h4>{tr("مستخرجة آلياً · بانتظار اعتمادك", "Extracted automatically · awaiting your approval")}</h4>
          {data.suggestions.map((s) => (
            <SuggestionItem key={s.sid} s={s} projectId={projectId} />
          ))}
        </div>
      )}

      <h4 style={{ marginTop: 18 }}>{tr("قواعد الأسلوب المطبّقة", "Style rules applied")}</h4>
      <ul className="rules">
        {data?.style_rules.map((r, i) => <li key={i}>{r}</li>)}
      </ul>
      <Link to={`/memory/${projectId}`}>{tr("فتح ذاكرة الرواية", "Open novel memory")}</Link>
    </aside>
  );
}
