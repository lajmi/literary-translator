import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, Navigate, useNavigate, useParams, useSearchParams } from "react-router";
import {
  del,
  displayed,
  get,
  post,
  streamNdjson,
  type ChapterDetail,
  type CharacterEntry,
  type ContinueInfo,
  type ProgressEvent,
  type ProjectSummary,
  type Segment,
  type TermEntry,
} from "../api";
import { API_BASE } from "../config";
import { ImageIcon, PlusIcon, RefreshIcon, SearchIcon } from "../components/Icons";
import { useHealth } from "../components/Layout";
import Modal from "../components/Modal";
import { chapters as chaptersLabel } from "../lib/arabic";
import { useSaveQueue } from "../lib/saveQueue";
import AddSegmentForm from "./editor/AddSegmentForm";
import HistoryModal, { useRevisions } from "./editor/HistoryModal";
import SegmentRow from "./editor/SegmentRow";
import SidePanel from "./editor/SidePanel";
import { useProjects } from "./ProjectsPage";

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
  if (!p) return <div className="empty">لا مشاريع بعد. أنشئ مشروعاً واستورد فصلاً من صفحة المشاريع.</div>;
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
  const [q, setQ] = useState("");
  const list = (project?.chapters ?? []).filter((c) => !q || c.title.toLowerCase().includes(q.toLowerCase()));
  return (
    <aside className="chapters">
      <Link to={project ? `/projects/${project.id}` : "/"} className="ptitle" style={{ color: "inherit", textDecoration: "none" }} title="جدول الفصول">
        {project?.title ?? "…"}
      </Link>
      <div className="muted" style={{ fontSize: 12, padding: "2px 6px" }}>
        {project ? chaptersLabel(project.chapters_total) : ""}
      </div>
      <label className="search">
        <SearchIcon size={14} />
        <input placeholder="بحث في الفصول" value={q} onChange={(e) => setQ(e.target.value)} />
      </label>
      <div className="chapter-list">
        {list.map((c) => {
          const translated = c.total - (c.counts.pending ?? 0) - (c.counts.failed ?? 0);
          return (
            <button
              key={c.id}
              className={`chapter-item ${c.id === chapterId ? "active" : ""}`}
              onClick={() => navigate(`/editor/${project!.id}/${c.id}`)}
            >
              <span dir="auto">{c.title}</span>
              <span className="count">
                {translated ? `${c.counts.approved ?? 0}/${c.total}` : "لم يُترجم"}
              </span>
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
  const [translating, setTranslating] = useState<Set<number>>(new Set()); // positions
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [modal, setModal] = useState<"history" | "image" | "delete" | null>(null);
  const [adding, setAdding] = useState<{ after: number | null } | null>(null); // null after = end
  const abort = useRef<AbortController | null>(null);

  const segments: Segment[] = useMemo(
    () => saver.overlay(chapter.data?.segments ?? []),
    [chapter.data, saver.pendingCount],
  );
  const selectedSeg = segments.find((s) => s.id === selected);

  useEffect(() => {
    setSelected(undefined);
    setEditing(undefined);
    return () => abort.current?.abort();
  }, [chapterId]);
  useEffect(() => {
    if (selected === undefined && segments.length)
      setSelected(segments.some((s) => s.id === wanted) ? wanted : segments[0].id);
  }, [segments, selected, wanted]);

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

  const translateRest = async () => {
    setRunError(null);
    const todo = segments.filter((s) => s.status === "pending" || s.status === "failed");
    setTranslating(new Set(todo.map((s) => s.position)));
    setProgress({ done: 0, total: todo.length });
    abort.current = new AbortController();
    try {
      await streamNdjson(
        `/chapters/${chapterId}/translate`,
        (ev: ProgressEvent) => {
          if (ev.event === "segment" && ev.position != null) {
            updateSegment(ev.position, (s) => ({
              ...s,
              machine_text: ev.text ?? s.machine_text,
              status: s.status === "pending" || s.status === "failed" ? "machine_draft" : s.status,
              glossary_warning: ev.warnings?.length ? ev.warnings : null,
              gender_warning: ev.gender?.length ? ev.gender : null,
            }));
            setTranslating((t) => new Set([...t].filter((p) => p !== ev.position)));
          } else if (ev.event === "failed" && ev.position != null) {
            updateSegment(ev.position, (s) => ({ ...s, status: "failed", error: ev.error ?? null }));
            setTranslating((t) => new Set([...t].filter((p) => p !== ev.position)));
          } else if (ev.event === "group" || ev.event === "done") {
            setProgress({ done: (ev.done ?? 0) + (ev.failed ?? 0), total: ev.total ?? 0 });
          } else if (ev.event === "error") {
            setRunError(ev.detail ?? "خطأ في الترجمة");
          }
        },
        abort.current.signal,
      );
    } catch (err) {
      if ((err as Error).name !== "AbortError") setRunError((err as Error).message);
    } finally {
      setTranslating(new Set());
      setProgress(null);
      refreshAll();
    }
  };

  const retranslate = useMutation({
    mutationFn: (seg: Segment) => post<Segment>(`/segments/${seg.id}/translate`),
    onMutate: (seg) => setTranslating((t) => new Set([...t, seg.position])),
    onSuccess: (saved) => updateSegment(saved.position, () => saved),
    onError: (err) => setRunError((err as Error).message),
    onSettled: (_d, _e, seg) => {
      setTranslating((t) => new Set([...t].filter((p) => p !== seg.position)));
      refreshAll();
    },
  });

  const addSegment = useMutation({
    mutationFn: ({ text, after }: { text: string; after: number | null }) =>
      post<Segment>(`/chapters/${chapterId}/segments`, {
        source_text: text,
        ...(after !== null ? { after_segment_id: after } : {}),
      }),
    onSuccess: (seg) => {
      setAdding(null);
      setSelected(seg.id);
      refreshAll();
    },
  });

  const deleteSegment = useMutation({
    mutationFn: (seg: Segment) => del(`/segments/${seg.id}`),
    onSuccess: (_r, seg) => {
      const i = segments.findIndex((s) => s.id === seg.id);
      const next = segments[i + 1] ?? segments[i - 1];
      setSelected(next?.id);
      setModal(null);
      refreshAll();
    },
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
    return <div className="empty">لا فصول في هذا المشروع بعد. استورد فصلاً من صفحة المشاريع.</div>;
  }

  const pendingCount = segments.filter((s) => s.status === "pending" || s.status === "failed").length;
  const engineDown = saver.offline || chapter.error != null;
  const saveChip = saver.pendingCount ? (
    <span className="chip warn">غير محفوظ ({saver.pendingCount})</span>
  ) : (
    <span className="chip ok">حُفظ تلقائياً</span>
  );

  return (
    <div className="editor">
      <ChapterColumn project={project} chapterId={chapterId} />
      <section className="workspace">
        {engineDown && (
          <div className="offline-banner">
            المحرّك غير متاح. تعديلاتك محفوظة على هذا الجهاز وستُرسل تلقائياً عند عودته.
          </div>
        )}
        <div className="topbar">
          <h3 dir="auto">{chapter.data?.title ?? "…"}</h3>
          {saveChip}
          <span className="chip ltr">{health.data?.model || "—"} · local</span>
          {progress && (
            <span className="chip ok">
              يُترجم {progress.done}/{progress.total}
            </span>
          )}
          <span className="spacer" />
          <button className="btn" disabled={!selectedSeg} onClick={() => setModal("history")}>
            سجل التعديلات
          </button>
          <button className="btn" disabled title="قريباً">
            تصدير
          </button>
          {progress ? (
            <button className="btn" onClick={() => abort.current?.abort()}>
              إيقاف
            </button>
          ) : (
            <button className="btn primary" disabled={!pendingCount} onClick={translateRest}>
              <RefreshIcon /> ترجمة باقي الفصل
            </button>
          )}
        </div>
        {(runError || saver.error) && (
          <div className="error-box" style={{ margin: "12px 22px 0" }}>
            {runError ?? saver.error}{" "}
            <button className="btn small ghost" onClick={() => (setRunError(null), saver.clearError())}>
              ×
            </button>
          </div>
        )}
        <div className="segments">
          <div className="colheads">
            <span>الترجمة · العربية</span>
            <span className="ltr" style={{ display: "flex", justifyContent: "space-between" }}>
              <span>Original · English</span>
              {chapter.data?.has_image && (
                <button className="btn small" onClick={() => setModal("image")}>
                  <ImageIcon /> عرض الصورة الأصلية
                </button>
              )}
            </span>
          </div>
          {chapter.isLoading && <div className="empty">…</div>}
          {segments.map((seg) => (
            <Fragment key={seg.id}>
              <SegmentRow
                seg={seg}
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
                onAddAfter={() => (setAdding({ after: seg.id }), addSegment.reset())}
                onDelete={() => (setSelected(seg.id), setModal("delete"))}
              />
              {adding?.after === seg.id && (
                <AddSegmentForm
                  label="مقطع جديد بعد هذا المقطع"
                  busy={addSegment.isPending}
                  error={addSegment.error?.message}
                  onSave={(text) => addSegment.mutate({ text, after: seg.id })}
                  onCancel={() => setAdding(null)}
                />
              )}
            </Fragment>
          ))}
          {adding?.after === null ? (
            <AddSegmentForm
              label="مقطع جديد في نهاية الفصل"
              busy={addSegment.isPending}
              error={addSegment.error?.message}
              onSave={(text) => addSegment.mutate({ text, after: null })}
              onCancel={() => setAdding(null)}
            />
          ) : (
            chapter.data && (
              <button className="btn" onClick={() => (setAdding({ after: null }), addSegment.reset())}>
                <PlusIcon /> إضافة مقطع في نهاية الفصل
              </button>
            )
          )}
        </div>
      </section>
      <SidePanel segmentId={selected} projectId={projectId} />

      {modal === "history" && selected !== undefined && (
        <HistoryModal segmentId={selected} onClose={() => setModal(null)} />
      )}
      {modal === "delete" && selectedSeg && (
        <Modal title="حذف المقطع" onClose={() => setModal(null)}>
          <p className="ltr en" style={{ background: "var(--bg)", padding: 12, borderRadius: 8 }}>
            {selectedSeg.source_text}
          </p>
          <p className="muted">يختفي المقطع من الفصل ومن الترجمة، ويبقى سجلّ تعديلاته محفوظاً.</p>
          {deleteSegment.error && <div className="error-box">{deleteSegment.error.message}</div>}
          <div className="buttons">
            <button
              className="btn primary"
              style={{ background: "var(--red)", borderColor: "var(--red)" }}
              disabled={deleteSegment.isPending}
              onClick={() => deleteSegment.mutate(selectedSeg)}
            >
              حذف
            </button>
            <button className="btn" onClick={() => setModal(null)}>
              إلغاء
            </button>
          </div>
        </Modal>
      )}
      {modal === "image" && (
        <Modal title="الصورة الأصلية" onClose={() => setModal(null)} wide>
          <img src={`${API_BASE}/chapters/${chapterId}/image`} alt="" style={{ width: "100%" }} />
        </Modal>
      )}
    </div>
  );
}
