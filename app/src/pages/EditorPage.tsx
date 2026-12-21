import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, Navigate, useNavigate, useParams, useSearchParams } from "react-router";
import {
  del,
  displayed,
  get,
  post,
  type ChapterDetail,
  type CharacterEntry,
  type ContinueInfo,
  type ProjectSummary,
  type Segment,
  type TermEntry,
} from "../api";
import { ImageIcon, PlusIcon, RefreshIcon, SearchIcon } from "../components/Icons";
import { useHealth } from "../components/Layout";
import { useToast } from "../components/Toast";
import { chapters as chaptersLabel } from "../lib/arabic";
import { useSaveQueue } from "../lib/saveQueue";
import { isActive, useChapterTranslation, useTranslations } from "../lib/translations";
import NewSegmentCard from "./editor/NewSegmentCard";
import SourcesModal, { useSources } from "./editor/SourcesModal";
import HistoryModal, { useRevisions } from "./editor/HistoryModal";
import SegmentRow from "./editor/SegmentRow";
import SidePanel from "./editor/SidePanel";
import SearchResultsList, { MIN_QUERY } from "./search/SearchResults";
import { useProjects } from "./ProjectsPage";
import { tr } from "../i18n";

/** /editor without ids: open the last edited chapter, else the first project. */
export function EditorIndex() {
  const cont = useQuery({ queryKey: ["continue"], queryFn: () => get<ContinueInfo | null>("/continue") });
  const projects = useProjects();
  if (cont.isLoading || projects.isLoading) return <div className="empty">…</div>;
  if (cont.data)
    return (
      <Navigate
        to={`/editor/${cont.data.project_id}/${cont.data.chapter_id}?s=${cont.data.segment_id}`}
        replace
      />
    );
  const p = projects.data?.[0];
  if (!p)
    return (
      <div className="empty">
        {tr("لا مشاريع بعد. أنشئ مشروعاً واستورد فصلاً من صفحة المشاريع.", "No projects yet. Create a project and import a chapter from the Projects page.")}
      </div>
    );
  return <Navigate to={p.chapters[0] ? `/editor/${p.id}/${p.chapters[0].id}` : "/"} replace />;
}

/** Arabic forms of the project's approved names/terms, for highlighting. */
function useHighlightForms(projectId: number) {
  return useQuery({
    queryKey: ["highlights", projectId],
    queryFn: async () => {
      const [chars, terms] = await Promise.all([
        get<CharacterEntry[]>(`/projects/${projectId}/memory/characters?status=approved`),
        get<TermEntry[]>(`/projects/${projectId}/memory/glossary?status=approved`),
      ]);
      const forms = [
        ...chars.flatMap((c) => [c.name_ar, ...c.aliases.map((a) => a.ar)]),
        ...terms.flatMap((t) => [t.term_ar, ...t.aliases]),
      ];
      return [...new Set(forms.filter((f) => f.length > 1))].sort((a, b) => b.length - a.length);
    },
  });
}

function ChapterColumn({ project, chapterId }: { project?: ProjectSummary; chapterId: number }) {
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const [q, setQ] = useState(search.get("q") ?? ""); // ?q= keeps a search open across results
  const list = (project?.chapters ?? []).filter((c) => !q || c.title.toLowerCase().includes(q.toLowerCase()));
  const jobs = useTranslations();
  return (
    <aside className="chapters">
      <Link to={project ? `/projects/${project.id}` : "/"} className="ptitle" style={{ color: "inherit", textDecoration: "none" }} title={tr("جدول الفصول", "Chapter table")}>
        {project?.title ?? "…"}
      </Link>
      <div className="muted" style={{ fontSize: 12, padding: "2px 6px" }}>
        {project ? chaptersLabel(project.chapters_total) : ""}
      </div>
      <label className="search">
        <SearchIcon size={14} />
        <input
          placeholder={tr("بحث في الفصول والنص", "Search chapters and text")}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && setQ("")}
        />
      </label>
      {project && <SearchResultsList projectId={project.id} query={q} compact />}
      {q.trim().length >= MIN_QUERY && list.length > 0 && <div className="search-summary muted">{tr("فصول", "Chapters")}</div>}
      <div className="chapter-list">
        {list.map((c) => {
          const translated = c.total - (c.counts.pending ?? 0) - (c.counts.failed ?? 0);
          const job = jobs.data?.find((j) => j.chapter_id === c.id && isActive(j));
          return (
            <button
              key={c.id}
              className={`chapter-item ${c.id === chapterId ? "active" : ""}`}
              onClick={() => navigate(`/editor/${project!.id}/${c.id}`)}
            >
              <span dir="auto">{c.title}</span>
              {job ? (
                <span className="count translating-count" title={tr("يُترجم الآن", "Translating now")}>
                  <span className="spinner" aria-hidden />
                  {job.state === "queued" ? tr("ينتظر", "Queued") : `${job.done + job.failed}/${job.total}`}
                </span>
              ) : (
                <span className="count">{translated ? `${c.counts.approved ?? 0}/${c.total}` : tr("لم يُترجم", "Not translated")}</span>
              )}
            </button>
          );
        })}
      </div>
    </aside>
  );
}

export default function EditorPage() {
  const params = useParams();
  const [search] = useSearchParams();
  const wanted = Number(search.get("s")) || undefined; // ?s=<segment id> deep link
  const projectId = Number(params.projectId);
  const chapterId = Number(params.chapterId);
  const qc = useQueryClient();
  const health = useHealth();
  const projects = useProjects();
  const project = projects.data?.find((p) => p.id === projectId);
  const chapter = useQuery({
    queryKey: ["chapter", chapterId],
    queryFn: () => get<ChapterDetail>(`/chapters/${chapterId}`),
    enabled: !!chapterId,
  });
  const forms = useHighlightForms(projectId);
  const saver = useSaveQueue();

  const [selected, setSelected] = useState<number | undefined>();
  const [editing, setEditing] = useState<number | undefined>();
  const [runError, setRunError] = useState<string | null>(null);
  // the translation runs in the engine: leaving this page doesn't stop it
  const translation = useChapterTranslation(chapterId);
  const job = translation.job;
  const [single, setSingle] = useState<Set<number>>(new Set()); // one-segment re-translations
  const translating = useMemo(
    () => new Set([...(translation.active && job ? job.remaining : []), ...single]),
    [translation.active, job, single],
  ); // positions being translated
  const progress = translation.active && job ? { done: job.done + job.failed, total: job.total } : null;
  const queued = job?.state === "queued";
  const jobError = job?.state === "failed" ? job.error : null;
  const [modal, setModal] = useState<"history" | "sources" | null>(null);
  // where a new section is being inserted: after a segment id, or null = at the top
  const [adding, setAdding] = useState<{ after: number | null } | null>(null);
  const toast = useToast();
  const sources = useSources(chapterId);
  const hasPages = (sources.data ?? []).some((p) => p.has_image);
  const autoTranslate = useRef(search.get("translate") === "1");

  const segments: Segment[] = useMemo(
    () => saver.overlay(chapter.data?.segments ?? []),
    [chapter.data, saver.pendingCount],
  );
  const selectedSeg = segments.find((s) => s.id === selected);

  useEffect(() => {
    setSelected(undefined);
    setEditing(undefined);
  }, [chapterId]);
  useEffect(() => {
    if (selected === undefined && segments.length)
      setSelected(segments.some((s) => s.id === wanted) ? wanted : segments[0].id);
  }, [segments, selected, wanted]);
  // a search result in this chapter (?s= changes without a chapter change)
  const appliedWanted = useRef(wanted);
  useEffect(() => {
    if (wanted !== appliedWanted.current && segments.some((s) => s.id === wanted)) {
      appliedWanted.current = wanted;
      setEditing(undefined);
      setSelected(wanted);
    }
  }, [wanted, segments]);

  const revisions = useRevisions(selected);
  const alternatives = useMemo(() => {
    if (!selectedSeg) return [];
    const current = displayed(selectedSeg);
    const seen = new Set([current]);
    const out: { text: string; model: string | null }[] = [];
    for (const r of [...(revisions.data ?? [])].reverse()) {
      if (r.source === "model" && r.after && !seen.has(r.after)) {
        seen.add(r.after);
        out.push({ text: r.after, model: r.model });
      }
    }
    return out.slice(0, 3);
  }, [revisions.data, selectedSeg]);

  const save = useCallback(
    (seg: Segment, change: Parameters<typeof saver.save>[2]) => saver.save(seg.id, seg.chapter_id, change),
    [saver],
  );
  const approve = useCallback(
    (seg: Segment, text?: string) =>
      save(seg, text !== undefined ? { final_text: text, status: "approved" } : { status: "approved" }),
    [save],
  );

  const updateSegment = (position: number, patch: (s: Segment) => Segment) =>
    qc.setQueryData<ChapterDetail>(["chapter", chapterId], (ch) =>
      ch && { ...ch, segments: ch.segments.map((s) => (s.position === position ? patch(s) : s)) },
    );

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ["chapter", chapterId] });
    qc.invalidateQueries({ queryKey: ["projects"] });
    qc.invalidateQueries({ queryKey: ["context"] });
    qc.invalidateQueries({ queryKey: ["revisions"] });
  };

  const translateRest = () => {
    setRunError(null);
    translation.start.mutate(false, { onError: (err) => setRunError((err as Error).message) });
  };

  const retranslate = useMutation({
    mutationFn: (seg: Segment) => post<Segment>(`/segments/${seg.id}/translate`),
    onMutate: (seg) => setSingle((t) => new Set([...t, seg.position])),
    onSuccess: (saved) => updateSegment(saved.position, () => saved),
    onError: (err) => setRunError((err as Error).message),
    onSettled: (_d, _e, seg) => {
      setSingle((t) => new Set([...t].filter((p) => p !== seg.position)));
      refreshAll();
    },
  });

  const addSegment = useMutation({
    mutationFn: async (v: { source: string; arabic: string; translate: boolean; after: number | null }) => {
      const seg = await post<Segment>(`/chapters/${chapterId}/segments`, {
        source_text: v.source,
        after_segment_id: v.after,
        ...(v.arabic.trim() ? { final_text: v.arabic } : {}),
      });
      return { seg, translate: v.translate };
    },
    onSuccess: async ({ seg, translate }) => {
      setAdding(null);
      setSelected(seg.id);
      await qc.invalidateQueries({ queryKey: ["chapter", chapterId] });
      qc.invalidateQueries({ queryKey: ["chapters", projectId] });
      if (translate) retranslate.mutate(seg);
    },
  });

  const deleteSegment = useMutation({
    mutationFn: (seg: Segment) => del(`/segments/${seg.id}`),
    onSuccess: (_r, seg) => {
      const i = segments.findIndex((s) => s.id === seg.id);
      setSelected((segments[i + 1] ?? segments[i - 1])?.id);
      refreshAll();
      qc.invalidateQueries({ queryKey: ["chapters", projectId] });
      toast({
        message: tr("حُذف المقطع", "Section deleted"),
        action: {
          label: tr("تراجع", "Undo"),
          run: () =>
            post<Segment>(`/segments/${seg.id}/restore`).then((restored) => {
              setSelected(restored.id);
              refreshAll();
            }),
        },
      });
    },
    onError: (err) => setRunError((err as Error).message),
  });

  // "Add and start translating" (new chapter page) opens the editor with ?translate=1.
  useEffect(() => {
    if (autoTranslate.current && chapter.data && !progress) {
      autoTranslate.current = false;
      if (segments.some((s) => s.status === "pending")) void translateRest();
    }
  });

  // Keyboard: Up/Down select, Enter edit, Ctrl+Enter approve (Esc is handled while editing).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (editing !== undefined || modal || adding) return;
      const target = e.target as HTMLElement;
      if (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
      const i = segments.findIndex((s) => s.id === selected);
      if (e.key === "ArrowDown" && i < segments.length - 1) {
        e.preventDefault();
        setSelected(segments[i + 1].id);
      } else if (e.key === "ArrowUp" && i > 0) {
        e.preventDefault();
        setSelected(segments[i - 1].id);
      } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && selectedSeg) {
        e.preventDefault();
        approve(selectedSeg);
      } else if (e.key === "Enter" && selectedSeg && !translating.has(selectedSeg.position)) {
        e.preventDefault();
        setEditing(selectedSeg.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [segments, selected, selectedSeg, editing, modal, adding, approve, translating]);

  if (!chapterId) {
    const first = project?.chapters[0];
    if (first) return <Navigate to={`/editor/${projectId}/${first.id}`} replace />;
    return (
      <div className="empty">
        {tr("لا فصول في هذا المشروع بعد. استورد فصلاً من صفحة المشاريع.", "No chapters in this project yet. Import a chapter from the Projects page.")}
      </div>
    );
  }

  const pendingCount = segments.filter((s) => s.status === "pending" || s.status === "failed").length;
  const insertHere = (after: number | null) => (
    <div className="insert-here">
      <button onClick={() => (setAdding({ after }), addSegment.reset())}>
        <PlusIcon size={13} /> {tr("إدراج مقطع هنا", "Insert a section here")}
      </button>
    </div>
  );
  const newCard = (after: number | null, number: number) => (
    <NewSegmentCard
      number={number}
      busy={addSegment.isPending}
      error={addSegment.error?.message}
      onSave={(source, arabic, translate) => addSegment.mutate({ source, arabic, translate, after })}
      onCancel={() => setAdding(null)}
    />
  );
  const engineDown = saver.offline || chapter.error != null;
  const count = tr(
    `${segments.length} ${segments.length === 1 ? "مقطع" : segments.length <= 10 ? "مقاطع" : "مقطعاً"}`,
    `${segments.length} ${segments.length === 1 ? "section" : "sections"}`,
  );
  const saveChip = saver.pendingCount ? (
    <span className="chip warn">
      {count} · {tr("غير محفوظ", "unsaved")} ({saver.pendingCount})
    </span>
  ) : (
    <span className="chip">
      {count} · {tr("حُفظ تلقائياً", "saved automatically")}
    </span>
  );

  return (
    <div className="editor">
      <ChapterColumn project={project} chapterId={chapterId} />
      <section className="workspace">
        {engineDown && (
          <div className="offline-banner">
            {tr(
              "المحرّك غير متاح. تعديلاتك محفوظة على هذا الجهاز وستُرسل تلقائياً عند عودته.",
              "The engine is unavailable. Your edits are kept on this computer and will be sent automatically when it is back.",
            )}
          </div>
        )}
        {chapter.data?.reference === "pending" && (
          <div className="info-banner">
            {tr("أضفتَ ترجمتك لهذا الفصل ولم تعتمدها بعد.", "You added your translation of this chapter but haven’t approved it yet.")}{" "}
            <Link to={`/align/${projectId}/${chapterId}`}>{tr("راجع مطابقة الفقرات واعتمدها", "Review the paragraph matching and approve it")}</Link>
          </div>
        )}
        <nav className="crumbs editor-crumbs">
          <Link to="/">{tr("المشاريع", "Projects")}</Link> › <Link to={`/projects/${projectId}`}>{project?.title ?? "…"}</Link> ›{" "}
          <bdi>{chapter.data?.title ?? "…"}</bdi>
        </nav>
        <div className="topbar">
          <h3 dir="auto">{chapter.data?.title ?? "…"}</h3>
          {saveChip}
          <span className="chip ltr">{health.data?.model || "—"} · local</span>
          {progress && (
            <span className="chip ok translating-chip">
              <span className="spinner" aria-hidden />
              {queued ? tr("في انتظار دوره للترجمة", "Waiting its turn") : `${tr("يُترجم", "Translating")} ${progress.done}/${progress.total}`}
            </span>
          )}
          <span className="spacer" />
          <button className="btn" disabled={!selectedSeg} onClick={() => setModal("history")}>
            {tr("سجل التعديلات", "Edit history")}
          </button>
          {progress ? (
            <button className="btn" disabled={translation.stop.isPending} onClick={() => translation.stop.mutate()}>
              {tr("إيقاف", "Stop")}
            </button>
          ) : (
            <button className="btn primary" disabled={!pendingCount} onClick={translateRest}>
              <RefreshIcon /> {tr("ترجمة المقاطع الجديدة", "Translate new sections")}{pendingCount ? ` (${pendingCount})` : ""}
            </button>
          )}
        </div>
        {(runError || jobError || saver.error) && (
          <div className="error-box" style={{ margin: "12px 22px 0" }}>
            {runError ?? jobError ?? saver.error}{" "}
            <button className="btn small ghost" onClick={() => {
                setRunError(null);
                saver.clearError();
                if (jobError) translation.stop.mutate(); // clears the finished job
              }}>
              ×
            </button>
          </div>
        )}
        <div className="segments">
          <div className="colheads">
            <span>{tr("الترجمة · العربية", "Translation · Arabic")}</span>
            <span className="ltr" style={{ display: "flex", justifyContent: "space-between" }}>
              <span>Original · English</span>
              {hasPages && (
                <button className="btn small" onClick={() => setModal("sources")}>
                  <ImageIcon /> {tr("عرض الصفحات الأصلية", "Show original pages")}
                </button>
              )}
            </span>
          </div>
          {chapter.isLoading && <div className="empty">…</div>}
          {chapter.data && (adding?.after === null ? newCard(null, 1) : insertHere(null))}
          {segments.map((seg, i) => (
            <Fragment key={seg.id}>
              <SegmentRow
                seg={seg}
                number={i + 1 + (adding?.after === null ? 1 : 0)}
                selected={seg.id === selected}
                editing={seg.id === editing}
                translating={translating.has(seg.position)}
                unsaved={saver.isPending(seg.id)}
                forms={forms.data ?? []}
                alternatives={seg.id === selected ? alternatives : []}
                onSelect={() => setSelected(seg.id)}
                onEdit={() => setEditing(seg.id)}
                onStopEdit={() => setEditing(undefined)}
                onSave={(text) => save(seg, { final_text: text })}
                onApprove={(text) => approve(seg, text)}
                onRetranslate={() => retranslate.mutate(seg)}
                onDelete={() => deleteSegment.mutate(seg)}
              />
              {adding?.after === seg.id ? newCard(seg.id, i + 2) : insertHere(seg.id)}
            </Fragment>
          ))}
        </div>
      </section>
      <SidePanel segmentId={selected} projectId={projectId} />

      {modal === "history" && selected !== undefined && (
        <HistoryModal segmentId={selected} onClose={() => setModal(null)} />
      )}
      {modal === "sources" && <SourcesModal chapterId={chapterId} onClose={() => setModal(null)} />}
    </div>
  );
}
