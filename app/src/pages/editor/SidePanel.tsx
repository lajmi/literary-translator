import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { get, post, type ContextEntry, type Learned, type SegmentContext, type Suggestion } from "../../api";
import LearnedCard from "../learning/LearnedCard";

const TYPE: Record<string, { label: string; cls: string }> = {
  character: { label: "شخصية", cls: "blue" },
  place: { label: "مكان", cls: "plum" },
  term: { label: "مصطلح", cls: "" },
  title: { label: "لقب", cls: "" },
  item: { label: "غرض", cls: "" },
  other: { label: "مصطلح", cls: "" },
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
      <div className="en ltr" style={{ textAlign: "right" }}>
        {s.en} · {typeOf(s).label}
      </div>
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
  if (segmentId === undefined) return <aside className="side muted">اختر مقطعاً.</aside>;
  const data = ctx.data;
  return (
    <aside className="side">
      <h4>في هذا المقطع</h4>
      {data?.entries.length ? (
        data.entries.map((e) => <Entity key={`${e.type}${e.id}`} e={e} />)
      ) : (
        <p className="muted" style={{ fontSize: 13 }}>لا أسماء ولا مصطلحات معتمدة في هذا المقطع.</p>
      )}

      {!!learned.data?.length && (
        <div className="suggest learned-box">
          <h4>تعلّمتُ من تعديلك</h4>
          <p className="muted" style={{ fontSize: 12.5, marginTop: -6 }}>
            غيّرتَ هذا في عدة مقاطع معتمدة. اعتمده ليُطبَّق في الفصول القادمة.
          </p>
          {learned.data.map((item) => (
            <LearnedCard key={item.id} item={item} compact currentSegment={segmentId} />
          ))}
          <Link to={`/memory/${projectId}?tab=learned`} style={{ fontSize: 12.5 }}>
            كل ما تعلّمته من تعديلاتك
          </Link>
        </div>
      )}

      {!!data?.suggestions.length && (
        <div className="suggest">
          <h4>مستخرجة آلياً · بانتظار اعتمادك</h4>
          {data.suggestions.map((s) => (
            <SuggestionItem key={s.sid} s={s} projectId={projectId} />
          ))}
        </div>
      )}

      <h4 style={{ marginTop: 18 }}>قواعد الأسلوب المطبّقة</h4>
      <ul className="rules">
        {data?.style_rules.map((r, i) => <li key={i}>{r}</li>)}
      </ul>
      <Link to={`/memory/${projectId}`}>فتح ذاكرة الرواية</Link>
    </aside>
  );
}
