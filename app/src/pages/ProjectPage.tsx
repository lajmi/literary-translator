import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { del, get, post, type ChapterRow, type TrashedChapter } from "../api";
import { PlusIcon, RefreshIcon, SearchIcon, TrashIcon } from "../components/Icons";
import Modal from "../components/Modal";
import { useToast } from "../components/Toast";
import { chapters as chaptersLabel, dateOf, relativeDay, sourceLabel } from "../lib/arabic";
import ExportDialog from "./export/ExportDialog";
import EditRateChart from "./learning/EditRateChart";
import SearchResultsList from "./search/SearchResults";
import { isActive, TranslationPill, useTranslations } from "../lib/translations";
import { useProjects } from "./ProjectsPage";
import { tr } from "../i18n";

export function useChapterRows(projectId: number) {
  return useQuery({
    queryKey: ["chapters", projectId],
    queryFn: () => get<ChapterRow[]>(`/projects/${projectId}/chapters`),
  });
}

/** Status pill of a chapter (screen 4). */
function status(r: ChapterRow): { label: string; cls: string } {
  const n = (k: keyof ChapterRow["counts"]) => r.counts[k] ?? 0;
  if (!r.total) return { label: tr("فارغ", "Empty"), cls: "white" };
  if (n("failed")) return { label: tr("فيه أخطاء", "Has errors"), cls: "red" };
  if (n("approved") === r.total) return { label: tr("معتمد", "Approved"), cls: "green" };
  if (n("pending") === r.total) return { label: tr("لم يُترجم", "Not translated"), cls: "white" };
  if (n("approved") || n("edited")) return { label: tr("قيد المراجعة", "In review"), cls: "amber" };
  return { label: tr("مسودة آلية", "Machine draft"), cls: "" };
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
    <Modal title={tr("سلة المحذوفات", "Trash")} onClose={onClose}>
      {trash.data?.length === 0 && <p className="muted">{tr("السلة فارغة.", "The trash is empty.")}</p>}
      {trash.data?.map((t) => (
        <div key={t.id} className="kv" style={{ alignItems: "center", padding: "10px 0" }}>
          <div>
            <bdi style={{ fontWeight: 600 }}>{t.title}</bdi>
            <div className="muted" style={{ fontSize: 12 }}>
              {tr("حُذف في", "deleted on")} {dateOf(t.deleted_at)} ·{" "}
              {tr(`يُفرَّغ بعد ${t.days_left} يوماً`, `emptied in ${t.days_left} days`)}
            </div>
          </div>
          <button className="btn small" onClick={() => restore.mutate(t.id)} disabled={restore.isPending}>
            {tr("استعادة", "Restore")}
          </button>
        </div>
      ))}
      <p className="muted" style={{ fontSize: 12 }}>
        {tr(
          "بعد 30 يوماً يخرج الفصل من السلة نهائياً، ويبقى سجلّ تعديلاته محفوظاً للتعلّم.",
          "After 30 days the chapter leaves the trash for good; its edit history is kept for learning.",
        )}
      </p>
      <div className="buttons">
        <button className="btn" onClick={onClose}>
          {tr("إغلاق", "Close")}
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
  const jobs = useTranslations();
  const [confirming, setConfirming] = useState<number | null>(null);
  const [showTrash, setShowTrash] = useState(false);
  const [picked, setPicked] = useState<Set<number>>(new Set()); // chapters ticked for translation
  const [queueing, setQueueing] = useState(false);
  const [queueError, setQueueError] = useState<string | null>(null);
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
        message: tr(`نُقل «${r.title}» إلى سلة المحذوفات`, `“${r.title}” moved to the trash`),
        action: { label: tr("تراجع", "Undo"), run: () => post(`/chapters/${r.id}/restore`).then(refresh) },
      });
    },
  });

  if (!project) return <div className="empty">{projects.isLoading ? "…" : tr("المشروع غير موجود.", "Project not found.")}</div>;
  const list = rows.data ?? [];
  const approved = list.filter((r) => r.total && (r.counts.approved ?? 0) === r.total).length;
  const lastChange = list.map((r) => r.updated_at ?? r.created_at).sort().pop();
  const byline = [project.original_title, project.author].filter(Boolean).join(" · ");
  const openChapter = (id: number) => navigate(`/editor/${project.id}/${id}`);
  const activeJob = (id: number) => jobs.data?.find((j) => j.chapter_id === id && isActive(j));
  const untranslated = (r: ChapterRow) => (r.counts.pending ?? 0) + (r.counts.failed ?? 0);
  const canQueue = list.filter((r) => untranslated(r) > 0 && !activeJob(r.id));
  const running = list.filter((r) => activeJob(r.id));
  const toggle = (id: number) =>
    setPicked((s) => {
      const next = new Set(s);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  /** Queue chapters in table order: the engine translates them one after another, and
   * goes on whatever page is open. */
  const queue = async (ids: number[]) => {
    setQueueing(true);
    setQueueError(null);
    let added = 0;
    try {
      for (const r of list) {
        if (!ids.includes(r.id)) continue;
        await post(`/chapters/${r.id}/translation`);
        added += 1;
      }
      setPicked(new Set());
      if (added > 1) toast({
          message: tr(
            `أُضيف ${added} فصول إلى قائمة الترجمة؛ تُترجم واحداً بعد الآخر.`,
            `${added} chapters added to the translation queue; they are translated one after another.`,
          ),
        });
    } catch (err) {
      setQueueError(tr(`تعذّر بدء الترجمة: ${(err as Error).message}`, `Could not start the translation: ${(err as Error).message}`));
    } finally {
      setQueueing(false);
      qc.invalidateQueries({ queryKey: ["translations"] });
    }
  };
  const stop = async (ids: number[]) => {
    await Promise.all(ids.map((id) => del(`/chapters/${id}/translation`).catch(() => undefined)));
    qc.invalidateQueries({ queryKey: ["translations"] });
  };
  const pickedIds = [...picked].filter((id) => canQueue.some((r) => r.id === id));

  return (
    <div className="page">
      <nav className="crumbs">
        <Link to="/">{tr("المشاريع", "Projects")}</Link> › <span>{project.title}</span>
      </nav>
      <div className="page-head" style={{ marginTop: 14 }}>
        <div>
          <h1 className="ar-display" style={{ fontSize: 36 }}>{project.title}</h1>
          {byline && <div className="byline ltr ui-start">{byline}</div>}
          <p className="sub" style={{ marginTop: 6 }}>
            {chaptersLabel(list.length)} ·{" "}
            {approved === 1 ? tr("فصل واحد معتمد", "1 approved") : tr(`${approved} معتمدة`, `${approved} approved`)}
            {lastChange && <> · {tr("آخر تعديل", "last edit")} {relativeDay(lastChange)}</>}
          </p>
        </div>
        <div className="toolbar" style={{ alignSelf: "flex-end" }}>
          <label className="search">
            <SearchIcon size={14} />
            <input
              placeholder={tr("ابحث في النص الإنجليزي أو الترجمة", "Search the English text or the translation")}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setQuery("")}
            />
          </label>
          <Link to={`/memory/${project.id}`} className="btn">{tr("ذاكرة الرواية", "Novel memory")}</Link>
          <button className="btn" disabled={!list.length} onClick={() => setShowExport(true)}>
            {tr("تصدير", "Export")}
          </button>
          <Link to={`/projects/${project.id}/chapters/new`} className="btn primary">
            <PlusIcon /> {tr("إضافة فصل", "Add chapter")}
          </Link>
        </div>
      </div>

      {query.trim() && (
        <div className="card search-card">
          <SearchResultsList projectId={project.id} query={query} />
        </div>
      )}

      {(canQueue.length > 0 || running.length > 0) && (
        <div className="translate-bar">
          {pickedIds.length > 0 ? (
            <>
              <button className="btn primary" disabled={queueing} onClick={() => queue(pickedIds)}>
                <RefreshIcon /> {tr("ترجمة الفصول المحددة", "Translate selected chapters")} ({pickedIds.length})
              </button>
              <button className="btn" onClick={() => setPicked(new Set())}>
                {tr("إلغاء التحديد", "Clear selection")}
              </button>
            </>
          ) : (
            canQueue.length > 0 && (
              <button className="btn primary" disabled={queueing} onClick={() => queue(canQueue.map((r) => r.id))}>
                <RefreshIcon /> {tr("ترجمة كل الفصول غير المترجمة", "Translate all untranslated chapters")} ({canQueue.length})
              </button>
            )
          )}
          {running.length > 0 && (
            <button className="btn" onClick={() => stop(running.map((r) => r.id))}>
              {tr("إيقاف الترجمة", "Stop translation")} ({running.length})
            </button>
          )}
          <span className="muted" style={{ fontSize: 12.5 }}>
            {tr(
              "حدّد فصولاً بالمربعات، أو ترجم فصلاً واحداً من زرّه. تُترجم الفصول واحداً بعد الآخر.",
              "Select chapters with the boxes, or translate one chapter with its button. Chapters are translated one after another.",
            )}
          </span>
        </div>
      )}
      {queueError && <div className="error-box">{queueError}</div>}

      <div className="card" style={{ overflow: "hidden" }}>
        <table className="data">
          <thead>
            <tr>
              <th style={{ width: 36 }}>
                <input
                  type="checkbox"
                  aria-label={tr("تحديد كل الفصول غير المترجمة", "Select all untranslated chapters")}
                  title={tr("تحديد كل الفصول غير المترجمة", "Select all untranslated chapters")}
                  disabled={!canQueue.length}
                  checked={canQueue.length > 0 && pickedIds.length === canQueue.length}
                  onChange={(e) => setPicked(new Set(e.target.checked ? canQueue.map((r) => r.id) : []))}
                />
              </th>
              <th style={{ width: 44 }}>#</th>
              <th>{tr("الفصل", "Chapter")}</th>
              <th>{tr("المصدر", "Source")}</th>
              <th>{tr("المقاطع", "Sections")}</th>
              <th>{tr("الحالة", "Status")}</th>
              <th>{tr("تاريخ الإضافة", "Added")}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {list.map((r) => {
              const st = status(r);
              return (
                <tr key={r.id} className={picked.has(r.id) ? "picked" : undefined}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={tr(`تحديد ${r.title}`, `Select ${r.title}`)}
                      disabled={!untranslated(r) || !!activeJob(r.id)}
                      checked={picked.has(r.id) && !activeJob(r.id)}
                      onChange={() => toggle(r.id)}
                    />
                  </td>
                  <td className="muted">{r.number}</td>
                  <td>
                    <button className="linklike" onClick={() => openChapter(r.id)}>
                      <bdi>{r.title}</bdi>
                    </button>
                  </td>
                  <td>{sourceLabel(r.source_type, r.pages)}</td>
                  <td>{r.total}</td>
                  <td>
                    <TranslationPill job={jobs.data?.find((j) => j.chapter_id === r.id && isActive(j))}>
                      <span className={`pill ${st.cls}`}>{st.label}</span>
                    </TranslationPill>
                  </td>
                  <td>{dateOf(r.created_at)}</td>
                  <td style={{ textAlign: "end", whiteSpace: "nowrap" }}>
                    {confirming === r.id ? (
                      <span className="confirm-inline">
                        {tr("حذف الفصل؟", "Delete the chapter?")}
                        <button
                          className="btn small danger"
                          disabled={remove.isPending}
                          onClick={() => remove.mutate(r)}
                        >
                          {tr("حذف", "Delete")}
                        </button>
                        <button className="btn small" onClick={() => setConfirming(null)}>
                          {tr("إلغاء", "Cancel")}
                        </button>
                      </span>
                    ) : (
                      <span className="toolbar" style={{ justifyContent: "flex-end", gap: 6 }}>
                        {activeJob(r.id) ? (
                          <button className="btn small" onClick={() => stop([r.id])}>
                            {tr("إيقاف", "Stop")}
                          </button>
                        ) : (
                          untranslated(r) > 0 && (
                            <button
                              className="btn small primary"
                              disabled={queueing}
                              title={tr(`ترجمة ${untranslated(r)} مقطعاً`, `Translate ${untranslated(r)} sections`)}
                              onClick={() => queue([r.id])}
                            >
                              {tr("ترجمة", "Translate")}
                            </button>
                          )
                        )}
                        <button className="btn small" onClick={() => openChapter(r.id)}>
                          {tr("فتح", "Open")}
                        </button>
                        <button className="btn small icon-danger" title={tr("حذف الفصل", "Delete chapter")} onClick={() => setConfirming(r.id)}>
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
          <div className="empty">{tr("لا فصول بعد. ابدأ بـ«إضافة فصل».", "No chapters yet. Start with “Add chapter”.")}</div>
        )}
      </div>
      {remove.error && <div className="error-box">{remove.error.message}</div>}

      <div style={{ marginTop: 18 }}>
        <EditRateChart projectId={project.id} />
      </div>

      <p className="muted" style={{ marginTop: 16, fontSize: 13 }}>
        {tr(
          "اضغط على اسم الفصل لفتحه في المحرر. الفصول المحذوفة تبقى 30 يوماً في",
          "Click a chapter’s name to open it in the editor. Deleted chapters stay for 30 days in the",
        )}{" "}
        <button className="linklike inline" onClick={() => setShowTrash(true)}>
          {tr("سلة المحذوفات", "trash")}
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
            toast({ message: tr(`صُدِّر إلى ${report.path}`, `Exported to ${report.path}`) });
          }}
        />
      )}
    </div>
  );
}
