import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { del, get, post, type ChapterRow, type TrashedChapter } from "../api";
import { PlusIcon, SearchIcon, TrashIcon } from "../components/Icons";
import Modal from "../components/Modal";
import { useToast } from "../components/Toast";
import { chapters as chaptersLabel, dateOf, relativeDay, sourceLabel } from "../lib/arabic";
import ExportDialog from "./export/ExportDialog";
import EditRateChart from "./learning/EditRateChart";
import SearchResultsList from "./search/SearchResults";
import { useProjects } from "./ProjectsPage";

export function useChapterRows(projectId: number) {
  return useQuery({
    queryKey: ["chapters", projectId],
    queryFn: () => get<ChapterRow[]>(`/projects/${projectId}/chapters`),
  });
}

/** Status pill of a chapter (screen 4). */
function status(r: ChapterRow): { label: string; cls: string } {
  const n = (k: keyof ChapterRow["counts"]) => r.counts[k] ?? 0;
  if (!r.total) return { label: "فارغ", cls: "white" };
  if (n("failed")) return { label: "فيه أخطاء", cls: "red" };
  if (n("approved") === r.total) return { label: "معتمد", cls: "green" };
  if (n("pending") === r.total) return { label: "لم يُترجم", cls: "white" };
  if (n("approved") || n("edited")) return { label: "قيد المراجعة", cls: "amber" };
  return { label: "مسودة آلية", cls: "" };
}

function TrashDialog({ projectId, onClose }: { projectId: number; onClose: () => void }) {
  const qc = useQueryClient();
  const trash = useQuery({
    queryKey: ["trash", projectId],
    queryFn: () => get<TrashedChapter[]>(`/projects/${projectId}/trash`),
  });
  const restore = useMutation({
    mutationFn: (id: number) => post(`/chapters/${id}/restore`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["trash", projectId] });
      qc.invalidateQueries({ queryKey: ["chapters", projectId] });
      qc.invalidateQueries({ queryKey: ["projects"] });
    },
  });
  return (
    <Modal title="سلة المحذوفات" onClose={onClose}>
      {trash.data?.length === 0 && <p className="muted">السلة فارغة.</p>}
      {trash.data?.map((t) => (
        <div key={t.id} className="kv" style={{ alignItems: "center", padding: "10px 0" }}>
          <div>
            <bdi style={{ fontWeight: 600 }}>{t.title}</bdi>
            <div className="muted" style={{ fontSize: 12 }}>
              حُذف في {dateOf(t.deleted_at)} · يُفرَّغ بعد {t.days_left} يوماً
            </div>
          </div>
          <button className="btn small" onClick={() => restore.mutate(t.id)} disabled={restore.isPending}>
            استعادة
          </button>
        </div>
      ))}
      <p className="muted" style={{ fontSize: 12 }}>
        بعد 30 يوماً يخرج الفصل من السلة نهائياً، ويبقى سجلّ تعديلاته محفوظاً للتعلّم.
      </p>
      <div className="buttons">
        <button className="btn" onClick={onClose}>
          إغلاق
        </button>
      </div>
    </Modal>
  );
}

export default function ProjectPage() {
  const projectId = Number(useParams().projectId);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const projects = useProjects();
  const project = projects.data?.find((p) => p.id === projectId);
  const rows = useChapterRows(projectId);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [showTrash, setShowTrash] = useState(false);
  const [params] = useSearchParams(); // ?q=<search>, ?export=1: deep links
  const [showExport, setShowExport] = useState(params.get("export") === "1");
  const [query, setQuery] = useState(params.get("q") ?? "");

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["chapters", projectId] });
    qc.invalidateQueries({ queryKey: ["trash", projectId] });
    qc.invalidateQueries({ queryKey: ["projects"] });
    qc.invalidateQueries({ queryKey: ["continue"] });
  };
  const remove = useMutation({
    mutationFn: (r: ChapterRow) => del(`/chapters/${r.id}`),
    onSuccess: (_x, r) => {
      setConfirming(null);
      refresh();
      toast({
        message: `نُقل «${r.title}» إلى سلة المحذوفات`,
        action: { label: "تراجع", run: () => post(`/chapters/${r.id}/restore`).then(refresh) },
      });
    },
  });

  if (!project) return <div className="empty">{projects.isLoading ? "…" : "المشروع غير موجود."}</div>;
  const list = rows.data ?? [];
  const approved = list.filter((r) => r.total && (r.counts.approved ?? 0) === r.total).length;
  const lastChange = list.map((r) => r.updated_at ?? r.created_at).sort().pop();
  const byline = [project.original_title, project.author].filter(Boolean).join(" · ");
  const openChapter = (id: number) => navigate(`/editor/${project.id}/${id}`);

  return (
    <div className="page">
      <nav className="crumbs">
        <Link to="/">المشاريع</Link> › <span>{project.title}</span>
      </nav>
      <div className="page-head" style={{ marginTop: 14 }}>
        <div>
          <h1 className="ar-display" style={{ fontSize: 36 }}>{project.title}</h1>
          {byline && <div className="byline ltr" style={{ textAlign: "right" }}>{byline}</div>}
          <p className="sub" style={{ marginTop: 6 }}>
            {chaptersLabel(list.length)} · {approved === 1 ? "فصل واحد معتمد" : `${approved} معتمدة`}
            {lastChange && <> · آخر تعديل {relativeDay(lastChange)}</>}
          </p>
        </div>
        <div className="toolbar" style={{ alignSelf: "flex-end" }}>
          <label className="search">
            <SearchIcon size={14} />
            <input
              placeholder="ابحث في النص الإنجليزي أو الترجمة"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setQuery("")}
            />
          </label>
          <Link to={`/memory/${project.id}`} className="btn">ذاكرة الرواية</Link>
          <button className="btn" disabled={!list.length} onClick={() => setShowExport(true)}>
            تصدير
          </button>
          <Link to={`/projects/${project.id}/chapters/new`} className="btn primary">
            <PlusIcon /> إضافة فصل
          </Link>
        </div>
      </div>

      {query.trim() && (
        <div className="card search-card">
          <SearchResultsList projectId={project.id} query={query} />
        </div>
      )}

      <div className="card" style={{ overflow: "hidden" }}>
        <table className="data">
          <thead>
            <tr>
              <th style={{ width: 44 }}>#</th>
              <th>الفصل</th>
              <th>المصدر</th>
              <th>المقاطع</th>
              <th>الحالة</th>
              <th>تاريخ الإضافة</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {list.map((r) => {
              const st = status(r);
              return (
                <tr key={r.id}>
                  <td className="muted">{r.number}</td>
                  <td>
                    <button className="linklike" onClick={() => openChapter(r.id)}>
                      <bdi>{r.title}</bdi>
                    </button>
                  </td>
                  <td>{sourceLabel(r.source_type, r.pages)}</td>
                  <td>{r.total}</td>
                  <td>
                    <span className={`pill ${st.cls}`}>{st.label}</span>
                  </td>
                  <td>{dateOf(r.created_at)}</td>
                  <td style={{ textAlign: "left", whiteSpace: "nowrap" }}>
                    {confirming === r.id ? (
                      <span className="confirm-inline">
                        حذف الفصل؟
                        <button
                          className="btn small danger"
                          disabled={remove.isPending}
                          onClick={() => remove.mutate(r)}
                        >
                          حذف
                        </button>
                        <button className="btn small" onClick={() => setConfirming(null)}>
                          إلغاء
                        </button>
                      </span>
                    ) : (
                      <span className="toolbar" style={{ justifyContent: "flex-end", gap: 6 }}>
                        <button className="btn small" onClick={() => openChapter(r.id)}>
                          فتح
                        </button>
                        <button className="btn small icon-danger" title="حذف الفصل" onClick={() => setConfirming(r.id)}>
                          <TrashIcon />
                        </button>
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {rows.isSuccess && !list.length && (
          <div className="empty">لا فصول بعد. ابدأ بـ«إضافة فصل».</div>
        )}
      </div>
      {remove.error && <div className="error-box">{remove.error.message}</div>}

      <div style={{ marginTop: 18 }}>
        <EditRateChart projectId={project.id} />
      </div>

      <p className="muted" style={{ marginTop: 16, fontSize: 13 }}>
        اضغط على اسم الفصل لفتحه في المحرر. الفصول المحذوفة تبقى 30 يوماً في{" "}
        <button className="linklike inline" onClick={() => setShowTrash(true)}>
          سلة المحذوفات
        </button>
        .
      </p>
      {showTrash && <TrashDialog projectId={project.id} onClose={() => setShowTrash(false)} />}
      {showExport && (
        <ExportDialog
          projectId={project.id}
          chapters={list}
          onClose={() => setShowExport(false)}
          onDone={(report) => {
            setShowExport(false);
            toast({ message: `صُدِّر إلى ${report.path}` });
          }}
        />
      )}
    </div>
  );
}
