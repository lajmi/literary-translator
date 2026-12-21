import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { del, get, patch, post, type ContinueInfo, type ProjectSummary, type TrashedProject } from "../api";
import { EditIcon, PlusIcon, SearchIcon, TrashIcon, UploadIcon } from "../components/Icons";
import ImportDialog from "../components/ImportDialog";
import Modal from "../components/Modal";
import { useToast } from "../components/Toast";
import { chapters, dateOf, relativeDay, segments } from "../lib/arabic";
import { isActive, TranslationPill, useTranslations } from "../lib/translations";
import { tr } from "../i18n";

const COVERS = ["#0e6b62", "#1f3a5f", "#3d2e4a", "#7a4b1e", "#2e5a3a", "#5b2333"];
export const coverColor = (id: number) => COVERS[(id - 1) % COVERS.length];

const STATUS: Record<ProjectSummary["status"], { label: string; cls: string }> = {
  active: { get label() { return tr("قيد العمل", "Active"); }, cls: "green" },
  paused: { get label() { return tr("متوقف", "Paused"); }, cls: "" },
  new: { get label() { return tr("جديد", "New"); }, cls: "amber" },
};

export function useProjects() {
  return useQuery({ queryKey: ["projects"], queryFn: () => get<ProjectSummary[]>("/projects") });
}

function byline(p: { original_title: string; author: string }) {
  return [p.original_title, p.author].filter(Boolean).join(" · ");
}

/** Card footer. Chapter titles may be English: <bdi> keeps them from scrambling the Arabic. */
function footer(p: ProjectSummary): React.ReactNode {
  const total = p.chapters_total;
  if (p.status === "new")
    return total ? `${chapters(total)} · ${tr("لم تبدأ بعد", "not started")}` : tr("لا فصول بعد", "No chapters yet");
  const next = p.chapters.find((c) => !c.approved);
  if (p.status === "paused")
    return (
      <>
        {tr(`${p.chapters_approved} من ${total} معتمد`, `${p.chapters_approved} of ${total} approved`)}
        {next && <> · {tr("التالي:", "Next:")} <bdi>{next.title}</bdi></>}
      </>
    );
  return (
    <>
      {next && <><bdi>{next.title}</bdi> {tr("قيد المراجعة", "in review")} · </>}
      {chapters(total)}
    </>
  );
}

function ContinueCard({ info, onOpen }: { info: ContinueInfo; onOpen: () => void }) {
  return (
    <div className="card continue">
      <div className="cover" style={{ background: coverColor(info.project_id) }}>
        {info.project_title}
      </div>
      <div className="info">
        <div className="eyebrow">{tr("تابع من حيث توقفت", "Continue where you left off")}</div>
        <div className="title">{info.project_title}</div>
        {byline(info) && <div className="byline ltr ui-start">{byline(info)}</div>}
        <div className="meta">
          <bdi>{info.chapter_title}</bdi> ·{" "}
          {tr(
            `اعتمدتَ ${info.segments_approved} من ${segments(info.segments_total)}`,
            `${info.segments_approved} of ${segments(info.segments_total)} approved`,
          )}{" "}
          · {tr("آخر جلسة", "last session")} {relativeDay(info.at)}
        </div>
      </div>
      <button className="btn primary" onClick={onOpen}>
        {tr("متابعة الترجمة", "Continue translating")}
      </button>
    </div>
  );
}

function ProjectCard({
  p,
  onOpen,
  onEdit,
  onDelete,
  deleting,
}: {
  p: ProjectSummary;
  onOpen: () => void;
  onEdit: () => void;
  onDelete: () => void;
  deleting: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const jobs = useTranslations();
  // the running one first, else a queued one
  const running =
    jobs.data?.find((j) => j.project_id === p.id && j.state === "running") ??
    jobs.data?.find((j) => j.project_id === p.id && isActive(j));
  const ratio = p.chapters_total ? p.chapters_approved / p.chapters_total : 0;
  const shown = ratio || (p.segments_total ? p.segments_approved / p.segments_total : 0);
  return (
    <div className="pcard-wrap">
      <button className="card pcard" onClick={onOpen}>
        <div className="cover" style={{ background: coverColor(p.id) }}>
          {p.title}
        </div>
        <div className="body">
          <div className="row">
            <span className="name">{p.title}</span>
            <TranslationPill job={running}>
              <span className={`pill ${STATUS[p.status].cls}`}>{STATUS[p.status].label}</span>
            </TranslationPill>
          </div>
          <div className="byline ltr ui-start">{byline(p) || " "}</div>
          <div className={`bar ${running ? "translating" : ""}`}>
            <div style={{ width: `${Math.round(shown * 100)}%` }} />
          </div>
          <div className="meta">
            {running?.state === "running" ? (
              <>
                {tr("يُترجم الآن:", "Translating now:")} <bdi>{running.chapter_title}</bdi>
              </>
            ) : (
              footer(p)
            )}
          </div>
        </div>
      </button>
      {confirming ? (
        <div className="pcard-confirm">
          <strong>
            {tr("حذف", "Delete")} «<bdi>{p.title}</bdi>»{tr("؟", "?")}
          </strong>
          <span>
            {tr(
              "يُنقل المشروع وفصوله إلى سلة المحذوفات، ويمكنك استعادته خلال 30 يوماً.",
              "The project and its chapters go to the trash; you can restore it within 30 days.",
            )}
          </span>
          <div className="toolbar" style={{ justifyContent: "center" }}>
            <button className="btn small danger" disabled={deleting} onClick={onDelete}>
              {tr("حذف", "Delete")}
            </button>
            <button className="btn small" onClick={() => setConfirming(false)}>
              {tr("إلغاء", "Cancel")}
            </button>
          </div>
        </div>
      ) : (
        <div className="pcard-actions">
          <button className="btn small" title={tr("تعديل المشروع", "Edit project")} aria-label={tr("تعديل المشروع", "Edit project")} onClick={onEdit}>
            <EditIcon /> {tr("تعديل", "Edit")}
          </button>
          <button
            className="btn small icon-danger"
            title={tr("حذف المشروع", "Delete project")}
            aria-label={tr("حذف المشروع", "Delete project")}
            onClick={() => setConfirming(true)}
          >
            <TrashIcon /> {tr("حذف", "Delete")}
          </button>
        </div>
      )}
    </div>
  );
}

/** New project, or editing one (title, original title, author). */
function ProjectDialog({ project, onClose }: { project?: ProjectSummary; onClose: () => void }) {
  const [title, setTitle] = useState(project?.title ?? "");
  const [original, setOriginal] = useState(project?.original_title ?? "");
  const [author, setAuthor] = useState(project?.author ?? "");
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: () => {
      const body = { title: title.trim(), original_title: original, author };
      return project ? patch(`/projects/${project.id}`, body) : post<{ id: number }>("/projects", body);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["continue"] });
      onClose();
    },
  });
  return (
    <Modal title={project ? tr("تعديل المشروع", "Edit project") : tr("مشروع جديد", "New project")} onClose={onClose}>
      <div className="field">
        <label>{tr("العنوان بالعربية", "Title in Arabic")}</label>
        <input value={title} onChange={(e) => setTitle(e.target.value)} autoFocus />
      </div>
      <div className="field">
        <label>{tr("العنوان الأصلي", "Original title")}</label>
        <input className="ltr" value={original} onChange={(e) => setOriginal(e.target.value)} />
      </div>
      <div className="field">
        <label>{tr("المؤلف", "Author")}</label>
        <input className="ltr" value={author} onChange={(e) => setAuthor(e.target.value)} />
      </div>
      {save.error && <div className="error-box">{save.error.message}</div>}
      <div className="buttons">
        <button className="btn primary" disabled={!title.trim() || save.isPending} onClick={() => save.mutate()}>
          {project ? tr("حفظ", "Save") : tr("إنشاء", "Create")}
        </button>
        <button className="btn" onClick={onClose}>
          {tr("إلغاء", "Cancel")}
        </button>
      </div>
    </Modal>
  );
}

function ProjectTrashDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const trash = useQuery({ queryKey: ["project-trash"], queryFn: () => get<TrashedProject[]>("/projects/trash") });
  const restore = useMutation({
    mutationFn: (id: number) => post(`/projects/${id}/restore`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["project-trash"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["continue"] });
    },
  });
  return (
    <Modal title={tr("المشاريع المحذوفة", "Deleted projects")} onClose={onClose}>
      {trash.data?.length === 0 && <p className="muted">{tr("لا مشاريع محذوفة.", "No deleted projects.")}</p>}
      {trash.data?.map((t) => (
        <div key={t.id} className="kv" style={{ alignItems: "center", padding: "10px 0" }}>
          <div>
            <bdi style={{ fontWeight: 600 }}>{t.title}</bdi>
            <div className="muted" style={{ fontSize: 12 }}>
              {chapters(t.chapters)} · {tr("حُذف في", "deleted on")} {dateOf(t.deleted_at)} ·{" "}
              {tr(`يُفرَّغ بعد ${t.days_left} يوماً`, `emptied in ${t.days_left} days`)}
            </div>
          </div>
          <button className="btn small" onClick={() => restore.mutate(t.id)} disabled={restore.isPending}>
            {tr("استعادة", "Restore")}
          </button>
        </div>
      ))}
      {restore.error && <div className="error-box">{restore.error.message}</div>}
      <p className="muted" style={{ fontSize: 12 }}>
        {tr(
          "بعد 30 يوماً يخرج المشروع من السلة نهائياً، ويبقى سجلّ تعديلاته محفوظاً للتعلّم.",
          "After 30 days the project leaves the trash for good; its edit history is kept for learning.",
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

export default function ProjectsPage() {
  const navigate = useNavigate();
  const projects = useProjects();
  const cont = useQuery({ queryKey: ["continue"], queryFn: () => get<ContinueInfo | null>("/continue") });
  const [query, setQuery] = useState("");
  const [dialog, setDialog] = useState<"new" | "import" | "trash" | null>(null);
  const [editing, setEditing] = useState<ProjectSummary | null>(null);
  const qc = useQueryClient();
  const toast = useToast();
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["projects"] });
    qc.invalidateQueries({ queryKey: ["project-trash"] });
    qc.invalidateQueries({ queryKey: ["continue"] });
  };
  const remove = useMutation({
    mutationFn: (p: ProjectSummary) => del(`/projects/${p.id}`),
    onSuccess: (_x, p) => {
      refresh();
      toast({
        message: tr(`نُقل «${p.title}» إلى سلة المحذوفات`, `“${p.title}” moved to the trash`),
        action: { label: tr("تراجع", "Undo"), run: () => post(`/projects/${p.id}/restore`).then(refresh) },
      });
    },
  });

  const list = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (projects.data ?? []).filter(
      (p) => !q || [p.title, p.original_title, p.author].some((s) => s.toLowerCase().includes(q)),
    );
  }, [projects.data, query]);

  const open = (p: ProjectSummary) => navigate(`/projects/${p.id}`);

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{tr("مشاريع الترجمة", "Translation projects")}</h1>
          <p className="sub">
            {tr("لكل رواية مشروع مستقل بذاكرته وقاموسه ودليل أسلوبه.", "Each novel has its own project with its memory, glossary and style guide.")}
          </p>
        </div>
        <div className="toolbar">
          <label className="search">
            <SearchIcon />
            <input placeholder={tr("ابحث عن رواية...", "Search for a novel...")} value={query} onChange={(e) => setQuery(e.target.value)} />
          </label>
          <button className="btn" onClick={() => setDialog("import")} disabled={!projects.data?.length}>
            <UploadIcon /> {tr("استيراد فصول", "Import chapters")}
          </button>
          <button className="btn primary" onClick={() => setDialog("new")}>
            <PlusIcon /> {tr("مشروع جديد", "New project")}
          </button>
        </div>
      </div>

      {projects.error && (
        <div className="error-box">
          {projects.error.message}
        </div>
      )}

      {cont.data && (
        <ContinueCard
          info={cont.data}
          onOpen={() =>
            navigate(`/editor/${cont.data!.project_id}/${cont.data!.chapter_id}?s=${cont.data!.segment_id}`)
          }
        />
      )}

      <h2>{tr("كل المشاريع", "All projects")}</h2>
      <div className="grid">
        {list.map((p) => (
          <ProjectCard
            key={p.id}
            p={p}
            onOpen={() => open(p)}
            onEdit={() => setEditing(p)}
            onDelete={() => remove.mutate(p)}
            deleting={remove.isPending}
          />
        ))}
        <button className="newcard" onClick={() => setDialog("new")}>
          <span className="plus">+</span>
          <strong>{tr("إنشاء مشروع جديد", "Create a new project")}</strong>
          <span>{tr("استورد ملف TXT أو DOCX أو صورة", "Import a TXT or DOCX file or an image")}</span>
        </button>
      </div>

      {remove.error && <div className="error-box" style={{ marginTop: 16 }}>{remove.error.message}</div>}
      <p className="muted" style={{ marginTop: 16, fontSize: 13 }}>
        {tr("المشاريع المحذوفة تبقى 30 يوماً في", "Deleted projects stay for 30 days in the")}{" "}
        <button className="linklike inline" onClick={() => setDialog("trash")}>
          {tr("سلة المحذوفات", "trash")}
        </button>
        .
      </p>

      {dialog === "new" && <ProjectDialog onClose={() => setDialog(null)} />}
      {dialog === "trash" && <ProjectTrashDialog onClose={() => setDialog(null)} />}
      {editing && <ProjectDialog project={editing} onClose={() => setEditing(null)} />}
      {dialog === "import" && projects.data && (
        <ImportDialog projects={projects.data} onClose={() => setDialog(null)} />
      )}
    </div>
  );
}
