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

const COVERS = ["#0e6b62", "#1f3a5f", "#3d2e4a", "#7a4b1e", "#2e5a3a", "#5b2333"];
export const coverColor = (id: number) => COVERS[(id - 1) % COVERS.length];

const STATUS: Record<ProjectSummary["status"], { label: string; cls: string }> = {
  active: { label: "قيد العمل", cls: "green" },
  paused: { label: "متوقف", cls: "" },
  new: { label: "جديد", cls: "amber" },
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
  if (p.status === "new") return total ? `${chapters(total)} · لم تبدأ بعد` : "لا فصول بعد";
  const next = p.chapters.find((c) => !c.approved);
  if (p.status === "paused")
    return (
      <>
        {p.chapters_approved} من {total} معتمد
        {next && <> · التالي: <bdi>{next.title}</bdi></>}
      </>
    );
  return (
    <>
      {next && <><bdi>{next.title}</bdi> قيد المراجعة · </>}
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
        <div className="eyebrow">تابع من حيث توقفت</div>
        <div className="title">{info.project_title}</div>
        {byline(info) && <div className="byline ltr" style={{ textAlign: "right" }}>{byline(info)}</div>}
        <div className="meta">
          <bdi>{info.chapter_title}</bdi> · اعتمدتَ {info.segments_approved} من {segments(info.segments_total)} ·
          آخر جلسة {relativeDay(info.at)}
        </div>
      </div>
      <button className="btn primary" onClick={onOpen}>
        متابعة الترجمة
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
          <div className="byline ltr">{byline(p) || " "}</div>
          <div className={`bar ${running ? "translating" : ""}`}>
            <div style={{ width: `${Math.round(shown * 100)}%` }} />
          </div>
          <div className="meta">
            {running?.state === "running" ? (
              <>
                يُترجم الآن: <bdi>{running.chapter_title}</bdi>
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
            حذف «<bdi>{p.title}</bdi>»؟
          </strong>
          <span>يُنقل المشروع وفصوله إلى سلة المحذوفات، ويمكنك استعادته خلال 30 يوماً.</span>
          <div className="toolbar" style={{ justifyContent: "center" }}>
            <button className="btn small danger" disabled={deleting} onClick={onDelete}>
              حذف
            </button>
            <button className="btn small" onClick={() => setConfirming(false)}>
              إلغاء
            </button>
          </div>
        </div>
      ) : (
        <div className="pcard-actions">
          <button className="btn small" title="تعديل المشروع" aria-label="تعديل المشروع" onClick={onEdit}>
            <EditIcon /> تعديل
          </button>
          <button
            className="btn small icon-danger"
            title="حذف المشروع"
            aria-label="حذف المشروع"
            onClick={() => setConfirming(true)}
          >
            <TrashIcon /> حذف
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
    <Modal title={project ? "تعديل المشروع" : "مشروع جديد"} onClose={onClose}>
      <div className="field">
        <label>العنوان بالعربية</label>
        <input value={title} onChange={(e) => setTitle(e.target.value)} autoFocus />
      </div>
      <div className="field">
        <label>العنوان الأصلي</label>
        <input className="ltr" value={original} onChange={(e) => setOriginal(e.target.value)} />
      </div>
      <div className="field">
        <label>المؤلف</label>
        <input className="ltr" value={author} onChange={(e) => setAuthor(e.target.value)} />
      </div>
      {save.error && <div className="error-box">{save.error.message}</div>}
      <div className="buttons">
        <button className="btn primary" disabled={!title.trim() || save.isPending} onClick={() => save.mutate()}>
          {project ? "حفظ" : "إنشاء"}
        </button>
        <button className="btn" onClick={onClose}>
          إلغاء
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
    <Modal title="المشاريع المحذوفة" onClose={onClose}>
      {trash.data?.length === 0 && <p className="muted">لا مشاريع محذوفة.</p>}
      {trash.data?.map((t) => (
        <div key={t.id} className="kv" style={{ alignItems: "center", padding: "10px 0" }}>
          <div>
            <bdi style={{ fontWeight: 600 }}>{t.title}</bdi>
            <div className="muted" style={{ fontSize: 12 }}>
              {chapters(t.chapters)} · حُذف في {dateOf(t.deleted_at)} · يُفرَّغ بعد {t.days_left} يوماً
            </div>
          </div>
          <button className="btn small" onClick={() => restore.mutate(t.id)} disabled={restore.isPending}>
            استعادة
          </button>
        </div>
      ))}
      {restore.error && <div className="error-box">{restore.error.message}</div>}
      <p className="muted" style={{ fontSize: 12 }}>
        بعد 30 يوماً يخرج المشروع من السلة نهائياً، ويبقى سجلّ تعديلاته محفوظاً للتعلّم.
      </p>
      <div className="buttons">
        <button className="btn" onClick={onClose}>
          إغلاق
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
        message: `نُقل «${p.title}» إلى سلة المحذوفات`,
        action: { label: "تراجع", run: () => post(`/projects/${p.id}/restore`).then(refresh) },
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
          <h1>مشاريع الترجمة</h1>
          <p className="sub">لكل رواية مشروع مستقل بذاكرته وقاموسه ودليل أسلوبه.</p>
        </div>
        <div className="toolbar">
          <label className="search">
            <SearchIcon />
            <input placeholder="ابحث عن رواية..." value={query} onChange={(e) => setQuery(e.target.value)} />
          </label>
          <button className="btn" onClick={() => setDialog("import")} disabled={!projects.data?.length}>
            <UploadIcon /> استيراد فصول
          </button>
          <button className="btn primary" onClick={() => setDialog("new")}>
            <PlusIcon /> مشروع جديد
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

      <h2>كل المشاريع</h2>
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
          <strong>إنشاء مشروع جديد</strong>
          <span>استورد ملف TXT أو DOCX أو صورة</span>
        </button>
      </div>

      {remove.error && <div className="error-box" style={{ marginTop: 16 }}>{remove.error.message}</div>}
      <p className="muted" style={{ marginTop: 16, fontSize: 13 }}>
        المشاريع المحذوفة تبقى 30 يوماً في{" "}
        <button className="linklike inline" onClick={() => setDialog("trash")}>
          سلة المحذوفات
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
