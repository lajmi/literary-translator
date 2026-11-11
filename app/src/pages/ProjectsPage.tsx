import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { get, post, type ContinueInfo, type ProjectSummary } from "../api";
import { PlusIcon, SearchIcon, UploadIcon } from "../components/Icons";
import ImportDialog from "../components/ImportDialog";
import Modal from "../components/Modal";
import { chapters, relativeDay, segments } from "../lib/arabic";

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

function ProjectCard({ p, onOpen }: { p: ProjectSummary; onOpen: () => void }) {
  const ratio = p.chapters_total ? p.chapters_approved / p.chapters_total : 0;
  const shown = ratio || (p.segments_total ? p.segments_approved / p.segments_total : 0);
  return (
    <button className="card pcard" onClick={onOpen}>
      <div className="cover" style={{ background: coverColor(p.id) }}>
        {p.title}
      </div>
      <div className="body">
        <div className="row">
          <span className="name">{p.title}</span>
          <span className={`pill ${STATUS[p.status].cls}`}>{STATUS[p.status].label}</span>
        </div>
        <div className="byline ltr">{byline(p) || " "}</div>
        <div className="bar">
          <div style={{ width: `${Math.round(shown * 100)}%` }} />
        </div>
        <div className="meta">{footer(p)}</div>
      </div>
    </button>
  );
}

function NewProjectDialog({ onClose }: { onClose: () => void }) {
  const [title, setTitle] = useState("");
  const [original, setOriginal] = useState("");
  const [author, setAuthor] = useState("");
  const qc = useQueryClient();
  const create = useMutation({
    mutationFn: () => post<{ id: number }>("/projects", { title, original_title: original, author }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      onClose();
    },
  });
  return (
    <Modal title="مشروع جديد" onClose={onClose}>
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
      {create.error && <div className="error-box">{create.error.message}</div>}
      <div className="buttons">
        <button className="btn primary" disabled={!title.trim()} onClick={() => create.mutate()}>
          إنشاء
        </button>
        <button className="btn" onClick={onClose}>
          إلغاء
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
  const [dialog, setDialog] = useState<"new" | "import" | null>(null);

  const list = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (projects.data ?? []).filter(
      (p) => !q || [p.title, p.original_title, p.author].some((s) => s.toLowerCase().includes(q)),
    );
  }, [projects.data, query]);

  const open = (p: ProjectSummary) => {
    const target = p.last_edit?.chapter_id ?? p.chapters[0]?.id;
    navigate(target ? `/editor/${p.id}/${target}` : `/editor/${p.id}`);
  };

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
          لا يمكن الاتصال بالمحرّك. شغّله بالأمر <code className="ltr">uv run engine serve</code> ثم أعد المحاولة.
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
          <ProjectCard key={p.id} p={p} onOpen={() => open(p)} />
        ))}
        <button className="newcard" onClick={() => setDialog("new")}>
          <span className="plus">+</span>
          <strong>إنشاء مشروع جديد</strong>
          <span>استورد ملف TXT أو DOCX أو صورة</span>
        </button>
      </div>

      {dialog === "new" && <NewProjectDialog onClose={() => setDialog(null)} />}
      {dialog === "import" && projects.data && (
        <ImportDialog projects={projects.data} onClose={() => setDialog(null)} />
      )}
    </div>
  );
}
