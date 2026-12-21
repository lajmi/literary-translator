import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { Navigate, useNavigate, useParams, useSearchParams } from "react-router";
import {
  del,
  get,
  patch,
  post,
  type CharacterEntry,
  type MemoryKind,
  type PhraseEntry,
  type ProjectSummary,
  type Learned,
  type StyleEntry,
  type Summary,
  type TermEntry,
} from "../api";
import { EditIcon, PlusIcon, TrashIcon, UploadIcon } from "../components/Icons";
import Modal from "../components/Modal";
import { useToast } from "../components/Toast";
import { inTauri, pickFile, pickSavePath } from "../lib/files";
import LearnedCard, { useLearnedRefresh } from "./learning/LearnedCard";
import EntryForm from "./memory/EntryForm";
import { useProjects } from "./ProjectsPage";

type Tab = "characters" | "glossary" | "phrasebook" | "style" | "summaries" | "suggestions" | "learned";
type Scope = "project" | "global";

const ADD_LABEL: Record<MemoryKind, string> = {
  characters: "إضافة شخصية",
  glossary: "إضافة مصطلح",
  phrasebook: "إضافة تعبير",
  style: "إضافة قاعدة",
};
const CATEGORY: Record<string, string> = { place: "مكان", term: "مصطلح", title: "لقب", item: "غرض", other: "أخرى" };
const GENDER: Record<string, string> = { male: "ذكر", female: "أنثى", unknown: "—" };

/** One changed Arabic form of an approved name or term. */
interface Rename {
  label: string; // the English name/term, for the dialog
  old: string;
  new: string;
}

interface RenamePreview {
  segments: number;
  chapters: number;
  occurrences: number;
  human: number;
  examples: { segment_id: number; chapter_title: string; position: number; before: string; after: string; old: string; new: string }[];
}

/** The approved Arabic forms that an edit changed: a character's name and aliases
 * (matched by their English), or a term. Suggested/rejected entries never reached
 * the translations as approved forms, so they are left out. */
function changedForms(before: Record<string, unknown> | null, after: unknown): Rename[] {
  if (!before || !after) return [];
  const a = after as Record<string, unknown>;
  if (a.status !== "approved") return [];
  const out: Rename[] = [];
  const add = (label: string, old: unknown, now: unknown) => {
    const o = String(old ?? "").trim();
    const n = String(now ?? "").trim();
    if (o && n && o !== n) out.push({ label, old: o, new: n });
  };
  if (a.kind === "characters") {
    add(String(a.name_en), before.name_ar, a.name_ar);
    const now = new Map((a.aliases as CharacterEntry["aliases"]).map((x) => [x.en, x.ar]));
    for (const al of (before.aliases as CharacterEntry["aliases"]) ?? []) {
      if (now.has(al.en)) add(al.en, al.ar, now.get(al.en));
    }
  } else if (a.kind === "glossary") {
    add(String(a.term_en), before.term_ar, a.term_ar);
  }
  return out;
}

/** After a name/term form changed: how many translated paragraphs contain the old
 * form, with examples, and the choice to rewrite them in every chapter. */
function RenameDialog({ projectId, renames, onClose }: { projectId: number; renames: Rename[]; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const previews = useQueries({
    queries: renames.map((r) => ({
      queryKey: ["rename-preview", projectId, r.old, r.new],
      queryFn: () => post<RenamePreview>(`/projects/${projectId}/memory/rename/preview`, { old: r.old, new: r.new }),
      staleTime: 0,
      gcTime: 0,
    })),
  });
  const loading = previews.some((q) => q.isPending);
  const found = renames
    .map((r, i) => ({ r, p: previews[i].data }))
    .filter((x): x is { r: Rename; p: RenamePreview } => !!x.p && x.p.segments > 0);
  const failed = previews.find((q) => q.error)?.error;
  const apply = useMutation({
    mutationFn: async () => {
      const segments = new Set<number>(); // a paragraph with two changed forms counts once
      for (const { r } of found) {
        const res = await post<{ segment_ids: number[] }>(`/projects/${projectId}/memory/rename`, {
          old: r.old,
          new: r.new,
        });
        res.segment_ids.forEach((id) => segments.add(id));
      }
      return segments.size;
    },
    onSuccess: (segments) => {
      for (const key of ["chapter", "chapters", "projects", "progress", "continue", "search", "revisions"]) {
        qc.invalidateQueries({ queryKey: [key] });
      }
      toast({ message: `عُدِّل ${segments} مقطعاً في الترجمات السابقة.` });
      onClose();
    },
  });

  const nothing = !loading && !failed && found.length === 0;
  useEffect(() => {
    if (nothing) onClose(); // the old form is in no translation: nothing to ask
  }, [nothing, onClose]);
  if (nothing) return null;
  return (
    <Modal title="تطبيق التغيير على الفصول المترجمة" onClose={onClose} wide>
      {loading && <p className="muted">أبحث في الفصول المترجمة…</p>}
      {failed && <div className="error-box">{failed.message}</div>}
      {found.map(({ r, p }) => (
        <div key={r.old + r.new} className="rename-block">
          <p>
            <bdi className="en">{r.label}</bdi>: وُجد «<bdi>{r.old}</bdi>» في {p.segments} مقطعاً من {p.chapters}{" "}
            {p.chapters === 1 ? "فصل" : "فصول"}
            {p.human > 0 && <span className="muted"> (منها {p.human} نصّ عدّلتَه أو اعتمدتَه)</span>}. هل تستبدل به «
            <bdi>{r.new}</bdi>»؟
          </p>
          {p.examples.map((e) => (
            <div key={e.segment_id} className="rename-example">
              <div className="muted">
                <bdi>{e.chapter_title}</bdi> · المقطع {e.position + 1}
              </div>
              <div className="rename-before">{e.before}</div>
              <div className="rename-after">{e.after}</div>
            </div>
          ))}
        </div>
      ))}
      {apply.error && <div className="error-box">{apply.error.message}</div>}
      <p className="muted" style={{ fontSize: 12 }}>
        تبقى حالة كل مقطع كما هي، ويُحفظ النصّ السابق في سجلّ التعديلات. الترجمات القادمة تستعمل الصيغة الجديدة في الحالتين.
      </p>
      <div className="buttons">
        <button className="btn primary" disabled={loading || !found.length || apply.isPending} onClick={() => apply.mutate()}>
          {apply.isPending ? "جارٍ التطبيق…" : "تطبيق على كل الفصول"}
        </button>
        <button className="btn" onClick={onClose} disabled={apply.isPending}>
          الترجمات القادمة فقط
        </button>
      </div>
    </Modal>
  );
}

/** Memory list of one kind in one scope ("project" or "global"). */
function useEntries<T>(projectId: number, kind: MemoryKind, scope: Scope = "project") {
  const path = scope === "global" ? `/memory/global/${kind}` : `/projects/${projectId}/memory/${kind}`;
  return useQuery({ queryKey: ["memory", projectId, kind, scope], queryFn: () => get<T[]>(path) });
}

export function MemoryIndex() {
  const projects = useProjects();
  if (projects.isLoading) return <div className="empty">…</div>;
  const p = projects.data?.find((x) => x.last_edit) ?? projects.data?.[0];
  return p ? <Navigate to={`/memory/${p.id}`} replace /> : <div className="empty">لا مشاريع بعد.</div>;
}

function Suggestions({ projectId, compact }: { projectId: number; compact?: boolean }) {
  const qc = useQueryClient();
  const sugg = useQuery({
    queryKey: ["memory", projectId, "suggestions"],
    queryFn: () =>
      get<{ characters: (CharacterEntry & { sid: string })[]; glossary: (TermEntry & { sid: string })[] }>(
        `/projects/${projectId}/memory/suggestions`,
      ),
  });
  const [editing, setEditing] = useState<string | null>(null);
  const [ar, setAr] = useState("");
  const act = useMutation({
    mutationFn: ({ sid, action, ar }: { sid: string; action: "approve" | "reject"; ar?: string }) =>
      post(`/projects/${projectId}/memory/suggestions/${sid}/${action}`, ar ? { ar } : {}),
    onSuccess: () => {
      setEditing(null);
      qc.invalidateQueries({ queryKey: ["memory", projectId] });
      qc.invalidateQueries({ queryKey: ["context"] });
      qc.invalidateQueries({ queryKey: ["highlights", projectId] });
    },
  });
  const items = [
    ...(sugg.data?.characters ?? []).map((c) => ({ sid: c.sid, en: c.name_en, ar: c.name_ar, type: "شخصية" })),
    ...(sugg.data?.glossary ?? []).map((t) => ({ sid: t.sid, en: t.term_en, ar: t.term_ar, type: CATEGORY[t.category] })),
  ];
  if (compact && !items.length) return null;
  return (
    <div className={compact ? "suggest" : "card"} style={compact ? { marginTop: 0 } : { padding: 18 }}>
      <h4 style={{ marginTop: 0 }}>مستخرجة آلياً · بانتظار اعتمادك</h4>
      {!items.length && <p className="muted">لا اقتراحات معلّقة.</p>}
      {items.slice(0, compact ? 3 : undefined).map((s) => (
        <div className="item" key={s.sid} style={{ marginBottom: 14 }}>
          {editing === s.sid ? (
            <input value={ar} onChange={(e) => setAr(e.target.value)} autoFocus style={{ width: "100%" }} />
          ) : (
            <strong className="ar-display" style={{ fontSize: 18 }}>{s.ar}</strong>
          )}
          <div className="en ltr" style={{ textAlign: "right", fontSize: 12.5, color: "var(--muted)" }}>
            {s.en} · {s.type}
          </div>
          <div className="toolbar" style={{ marginTop: 8 }}>
            <button
              className="btn primary small"
              onClick={() => act.mutate({ sid: s.sid, action: "approve", ar: editing === s.sid ? ar : undefined })}
            >
              اعتماد
            </button>
            <button className="btn small" onClick={() => (setEditing(s.sid), setAr(s.ar))}>
              تعديل
            </button>
            <button className="btn small" onClick={() => act.mutate({ sid: s.sid, action: "reject" })}>
              تجاهل
            </button>
          </div>
        </div>
      ))}
      {compact && items.length > 3 && <span className="muted">و{items.length - 3} أخرى في تبويب الاقتراحات.</span>}
    </div>
  );
}

export function useLearned(projectId: number) {
  return useQuery({
    queryKey: ["learned", "project", projectId],
    queryFn: () => get<Learned[]>(`/projects/${projectId}/learned`),
  });
}

/** "Learned" tab: substitutions found in the user's approved edits. */
function LearnedList({ projectId }: { projectId: number }) {
  const learned = useLearned(projectId);
  const refresh = useLearnedRefresh(projectId);
  const analyse = useMutation({
    mutationFn: () => post<Learned[]>(`/projects/${projectId}/learned/analyse`),
    onSuccess: refresh,
  });
  return (
    <div className="card" style={{ padding: 18 }}>
      <div className="toolbar" style={{ justifyContent: "space-between", marginBottom: 6 }}>
        <h4 style={{ margin: 0 }}>تعلّمتُ من تعديلاتك · بانتظار اعتمادك</h4>
        <button className="btn small" onClick={() => analyse.mutate()} disabled={analyse.isPending}>
          {analyse.isPending ? "جارٍ التحليل…" : "إعادة التحليل"}
        </button>
      </div>
      <p className="muted" style={{ fontSize: 13, marginTop: 0 }}>
        كل تغيير كرّرته في ثلاثة مقاطع معتمدة أو أكثر يُقترح هنا مصطلحاً أو تعبيراً أو قاعدة أسلوب. لا يُعتمد
        شيء دون موافقتك.
      </p>
      {learned.data?.length === 0 && <p className="muted">لا شيء بعد. اعتمد مزيداً من المقاطع المعدَّلة.</p>}
      {learned.data?.map((item) => <LearnedCard key={item.id} item={item} />)}
      {analyse.error && <div className="error-box">{analyse.error.message}</div>}
    </div>
  );
}

function Summaries({ project }: { project: ProjectSummary }) {
  const qc = useQueryClient();
  const results = useQueries({
    queries: project.chapters.map((c) => ({
      queryKey: ["summary", c.id],
      queryFn: () => get<Summary>(`/chapters/${c.id}/summary`).catch(() => null),
    })),
  });
  const make = useMutation({
    mutationFn: (chapterId: number) => post<Summary>(`/chapters/${chapterId}/summarize`),
    onSuccess: (_s, chapterId) => qc.invalidateQueries({ queryKey: ["summary", chapterId] }),
  });
  return (
    <div className="card">
      {project.chapters.map((c, i) => {
        const s = results[i].data;
        return (
          <div className="summary-row" key={c.id}>
            <div className="toolbar" style={{ justifyContent: "space-between" }}>
              <strong>{c.title}</strong>
              <button className="btn small" disabled={make.isPending} onClick={() => make.mutate(c.id)}>
                {make.isPending && make.variables === c.id ? "جارٍ التلخيص…" : s ? "إعادة التلخيص" : "تلخيص"}
              </button>
            </div>
            {s ? <p>{s.summary_ar}</p> : <div className="muted">لا ملخّص بعد.</div>}
          </div>
        );
      })}
      {make.error && <div className="error-box">{make.error.message}</div>}
    </div>
  );
}

export default function MemoryPage() {
  const projectId = Number(useParams().projectId);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const projects = useProjects();
  const project = projects.data?.find((p) => p.id === projectId);
  const [search] = useSearchParams();
  const [tab, setTab] = useState<Tab>(search.get("tab") === "learned" ? "learned" : "characters");
  const [scope, setScope] = useState<Scope>("project");
  const [form, setForm] = useState<{ kind: MemoryKind; entry: Record<string, unknown> | null } | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [renames, setRenames] = useState<Rename[] | null>(null);
  const closeRenames = useCallback(() => setRenames(null), []);

  const chars = useEntries<CharacterEntry>(projectId, "characters");
  const terms = useEntries<TermEntry>(projectId, "glossary");
  const phrases = useEntries<PhraseEntry>(projectId, "phrasebook", scope);
  const styleProject = useEntries<StyleEntry>(projectId, "style", "project");
  const styleGlobal = useEntries<StyleEntry>(projectId, "style", "global");
  const style = scope === "global" ? styleGlobal : styleProject;
  const learnedCount = useLearned(projectId).data?.length ?? 0;
  const suggCount =
    (chars.data?.filter((c) => c.status === "suggested").length ?? 0) +
    (terms.data?.filter((t) => t.status === "suggested").length ?? 0);

  const base = (kind: MemoryKind, s: Scope) =>
    s === "global" && (kind === "phrasebook" || kind === "style")
      ? `/memory/global/${kind}`
      : `/projects/${projectId}/memory/${kind}`;
  const scopeOf = (kind: MemoryKind): Scope => (kind === "phrasebook" || kind === "style" ? scope : "project");
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["memory", projectId] });
    qc.invalidateQueries({ queryKey: ["highlights", projectId] });
    qc.invalidateQueries({ queryKey: ["context"] });
  };

  const saveEntry = useMutation({
    mutationFn: ({ kind, id, body }: { kind: MemoryKind; id?: number; body: Record<string, unknown> }) =>
      id ? patch(`${base(kind, scopeOf(kind))}/${id}`, body) : post(base(kind, scopeOf(kind)), body),
    onSuccess: (saved, { id }) => {
      const changed = id ? changedForms(form?.entry ?? null, saved) : [];
      setForm(null);
      refresh();
      if (changed.length) setRenames(changed);
    },
  });
  const remove = useMutation({
    mutationFn: ({ kind, id }: { kind: MemoryKind; id: number }) => del(`${base(kind, scopeOf(kind))}/${id}`),
    onSuccess: refresh,
  });

  const csv = async (kind: MemoryKind, action: "import" | "export") => {
    setMessage(null);
    try {
      const path =
        action === "export"
          ? await pickSavePath(`${kind}.csv`)
          : await pickFile(["csv"], "CSV");
      if (!path) return;
      const r = await post<{ added?: number; updated?: number; rows?: number }>(
        `${base(kind, scopeOf(kind))}/${action}`,
        { path },
      );
      setMessage(
        action === "export" ? `صُدِّر ${r.rows} سطراً.` : `استُورد: ${r.added} جديد، ${r.updated} محدَّث.`,
      );
      refresh();
    } catch (err) {
      setMessage(`تعذّرت العملية: ${(err as Error).message}`);
    }
  };

  if (!project) return <div className="empty">{projects.isLoading ? "…" : "المشروع غير موجود."}</div>;
  const chapterNo = (id: number | null) => {
    const i = project.chapters.findIndex((x) => x.id === id); // order in the novel
    return i >= 0 ? `ف ${i + 1}` : "—";
  };
  const approvedChars = chars.data?.filter((c) => c.status === "approved") ?? [];
  const approvedTerms = terms.data?.filter((t) => t.status === "approved") ?? [];
  const kindOfTab = (["characters", "glossary", "phrasebook", "style"] as const).find((k) => k === tab);

  const rowActions = (kind: MemoryKind, entry: { id: number }) => (
    <td className="row-actions">
      <button className="btn ghost small" title="تعديل" onClick={() => setForm({ kind, entry: entry as never })}>
        <EditIcon />
      </button>
      <button
        className="btn ghost small"
        title="حذف"
        onClick={() => confirm("حذف هذا العنصر؟") && remove.mutate({ kind, id: entry.id })}
      >
        <TrashIcon />
      </button>
    </td>
  );

  const TABS: [Tab, string][] = [
    ["characters", `الشخصيات · ${approvedChars.length}`],
    ["glossary", `الأماكن والمصطلحات · ${approvedTerms.length}`],
    ["phrasebook", "التعابير"],
    ["style", "دليل الأسلوب"],
    ["summaries", "ملخصات الفصول"],
    ["suggestions", `الاقتراحات · ${suggCount}`],
    ["learned", `تعلّمتُ من تعديلاتك · ${learnedCount}`],
  ];

  return (
    <div className="page" style={{ maxWidth: 1240 }}>
      <div className="page-head">
        <div>
          <select
            className="breadcrumb"
            value={projectId}
            onChange={(e) => navigate(`/memory/${e.target.value}`)}
            title="تبديل الرواية"
          >
            {projects.data!.map((p) => (
              <option key={p.id} value={p.id}>{p.title}</option>
            ))}
          </select>
          <h1>ذاكرة الرواية</h1>
          <p className="sub">ما يعرفه المترجم عن هذه الرواية، ويستعمله في كل فصل جديد.</p>
        </div>
        {kindOfTab && (
          <button className="btn primary" onClick={() => setForm({ kind: kindOfTab, entry: null })}>
            <PlusIcon /> {ADD_LABEL[kindOfTab]}
          </button>
        )}
      </div>

      <div className="tabs">
        {TABS.map(([t, label]) => (
          <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>
            {label}
          </button>
        ))}
      </div>

      {kindOfTab && (
        <div className="table-tools">
          {(kindOfTab === "phrasebook" || kindOfTab === "style") && (
            <select value={scope} onChange={(e) => setScope(e.target.value as Scope)} className="btn small">
              <option value="project">هذه الرواية</option>
              <option value="global">عامة لكل الروايات</option>
            </select>
          )}
          <button className="btn small" disabled={!inTauri()} onClick={() => csv(kindOfTab, "import")}>
            <UploadIcon size={14} /> استيراد CSV
          </button>
          <button className="btn small" disabled={!inTauri()} onClick={() => csv(kindOfTab, "export")}>
            تصدير CSV
          </button>
          {message && <span className="muted">{message}</span>}
        </div>
      )}

      <div className="memory-layout">
        <div>
          {tab === "characters" && (
            <div className="card" style={{ overflow: "hidden" }}>
              <table className="data">
                <thead>
                  <tr>
                    <th>الاسم الأصلي</th>
                    <th>الترجمة المعتمدة</th>
                    <th>أسماء وألقاب أخرى</th>
                    <th>الجنس</th>
                    <th>الصلة</th>
                    <th>أول ظهور</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {approvedChars.map((c) => (
                    <tr key={c.id}>
                      <td className="en ltr" style={{ textAlign: "right" }}>{c.name_en}</td>
                      <td><strong className="ar-display" style={{ fontSize: 17 }}>{c.name_ar}</strong></td>
                      <td>
                        {c.aliases.length
                          ? c.aliases.map((a) => (
                              <div key={a.en}>
                                <span className="en ltr">{a.en}</span> ← {a.ar}
                              </div>
                            ))
                          : "—"}
                      </td>
                      <td>{GENDER[c.gender]}</td>
                      <td>{c.description || "—"}</td>
                      <td>{chapterNo(c.first_chapter_id)}</td>
                      {rowActions("characters", c)}
                    </tr>
                  ))}
                </tbody>
              </table>
              {!approvedChars.length && <div className="empty">لا شخصيات معتمدة بعد.</div>}
            </div>
          )}

          {tab === "glossary" && (
            <div className="card" style={{ overflow: "hidden" }}>
              <table className="data">
                <thead>
                  <tr>
                    <th>المصطلح الأصلي</th>
                    <th>الترجمة المعتمدة</th>
                    <th>صيغ أخرى</th>
                    <th>النوع</th>
                    <th>ملاحظات</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {approvedTerms.map((t) => (
                    <tr key={t.id}>
                      <td className="en ltr" style={{ textAlign: "right" }}>{t.term_en}</td>
                      <td><strong className="ar-display" style={{ fontSize: 17 }}>{t.term_ar}</strong></td>
                      <td>{t.aliases.join("، ") || "—"}</td>
                      <td>{CATEGORY[t.category]}</td>
                      <td>{t.notes || "—"}</td>
                      {rowActions("glossary", t)}
                    </tr>
                  ))}
                </tbody>
              </table>
              {!approvedTerms.length && <div className="empty">لا مصطلحات معتمدة بعد.</div>}
            </div>
          )}

          {tab === "phrasebook" && (
            <div className="card" style={{ overflow: "hidden" }}>
              <table className="data">
                <thead>
                  <tr>
                    <th>التعبير</th>
                    <th>الصيغ</th>
                    <th>الترجمة المفضّلة</th>
                    <th>ملاحظات</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {phrases.data?.map((p) => (
                    <tr key={p.id}>
                      <td className="en ltr" style={{ textAlign: "right" }}>{p.phrase_en}</td>
                      <td className="en ltr" style={{ textAlign: "right", color: "var(--muted)", fontSize: 13 }}>
                        {p.variants.join(", ")}
                      </td>
                      <td><strong className="ar-display" style={{ fontSize: 17 }}>{p.phrase_ar}</strong></td>
                      <td className="ltr" style={{ textAlign: "right", fontSize: 12.5 }}>{p.notes}</td>
                      {rowActions("phrasebook", p)}
                    </tr>
                  ))}
                </tbody>
              </table>
              {!phrases.data?.length && <div className="empty">لا تعابير في هذا النطاق.</div>}
            </div>
          )}

          {tab === "style" && (
            <div className="card" style={{ overflow: "hidden" }}>
              <table className="data">
                <tbody>
                  {style.data?.map((r) => (
                    <tr key={r.id}>
                      <td style={{ width: 40 }} className="muted">{r.position}</td>
                      <td>{r.rule_ar}</td>
                      {rowActions("style", r)}
                    </tr>
                  ))}
                </tbody>
              </table>
              {!style.data?.length && <div className="empty">لا قواعد في هذا النطاق.</div>}
            </div>
          )}

          {tab === "summaries" && <Summaries project={project} />}
          {tab === "suggestions" && <Suggestions projectId={projectId} />}
          {tab === "learned" && <LearnedList projectId={projectId} />}
        </div>

        <aside>
          {tab !== "suggestions" && <Suggestions projectId={projectId} compact />}
          <div className="card aside-card">
            <h4>المصطلحات</h4>
            {approvedTerms.slice(0, 8).map((t) => (
              <div className="kv" key={t.id}>
                <span className="en ltr">{t.term_en}</span>
                <strong>{t.term_ar}</strong>
              </div>
            ))}
            {!approvedTerms.length && <span className="muted">—</span>}
          </div>
          <div className="card aside-card">
            <h4>دليل الأسلوب</h4>
            <ul className="rules">
              {[...(styleGlobal.data ?? []), ...(styleProject.data ?? [])].slice(0, 6).map((r) => (
                <li key={r.id}>{r.rule_ar}</li>
              ))}
            </ul>
          </div>
        </aside>
      </div>

      {form && (
        <EntryForm
          kind={form.kind}
          entry={form.entry}
          title={form.entry ? "تعديل" : ADD_LABEL[form.kind]}
          error={saveEntry.error?.message}
          onClose={() => (setForm(null), saveEntry.reset())}
          onSubmit={(body) =>
            saveEntry.mutate({ kind: form.kind, id: (form.entry?.id as number) ?? undefined, body })
          }
        />
      )}
      {renames && <RenameDialog projectId={projectId} renames={renames} onClose={closeRenames} />}
    </div>
  );
}
