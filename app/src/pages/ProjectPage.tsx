import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { del, type ChapterProgress } from "../api";
import { EditIcon, PlusIcon, TrashIcon, UploadIcon } from "../components/Icons";
import ImportDialog from "../components/ImportDialog";
import Modal from "../components/Modal";
import TextChapterDialog from "../components/TextChapterDialog";
import { chapters as chaptersLabel, dateOf } from "../lib/arabic";
import { useProjects } from "./ProjectsPage";

/** Status of one chapter for the table. */
function chapterStatus(c: ChapterProgress): { label: string; cls: string } {
  const n = (k: keyof ChapterProgress["counts"]) => c.counts[k] ?? 0;
  if (!c.total) return { label: "فارغ", cls: "" };
  if (n("failed")) return { label: "فيه أخطاء", cls: "red" };
  if (c.approved) return { label: "معتمد", cls: "green" };
  if (n("pending") === c.total) return { label: "لم يُترجم", cls: "" };
  if (n("approved") || n("edited")) return { label: "قيد المراجعة", cls: "amber" };
  if (n("pending")) return { label: "مترجم جزئياً", cls: "blue" };
  return { label: "مسودة آلية", cls: "" };
}

export default function ProjectPage() {
  const projectId = Number(useParams().projectId);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const projects = useProjects();
  const project = projects.data?.find((p) => p.id === projectId);
  const [dialog, setDialog] = useState<"text" | "upload" | null>(null);
  const [toDelete, setToDelete] = useState<ChapterProgress | null>(null);

  const remove = useMutation({
    mutationFn: (chapterId: number) => del(`/chapters/${chapterId}`),
    onSuccess: () => {
      setToDelete(null);
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["continue"] });
    },
  });

  if (!project) return <div className="empty">{projects.isLoading ? "…" : "المشروع غير موجود."}</div>;
  const byline = [project.original_title, project.author].filter(Boolean).join(" · ");
  const open = (c: ChapterProgress) => navigate(`/editor/${project.id}/${c.id}`);

  return (
    <div className="page">
      <Link to="/" className="muted" style={{ textDecoration: "none", fontSize: 13 }}>
        → المشاريع
      </Link>
      <div className="page-head" style={{ marginTop: 10 }}>
        <div>
          <h1 className="ar-display" style={{ fontSize: 34 }}>{project.title}</h1>
          {byline && <div className="byline ltr" style={{ textAlign: "right" }}>{byline}</div>}
          <p className="sub" style={{ marginTop: 6 }}>
            {chaptersLabel(project.chapters_total)} · معتمد منها {project.chapters_approved} ·{" "}
            <Link to={`/memory/${project.id}`}>ذاكرة الرواية</Link>
          </p>
        </div>
        <div className="toolbar">
          <button className="btn" onClick={() => setDialog("upload")}>
            <UploadIcon /> رفع ملف
          </button>
          <button className="btn primary" onClick={() => setDialog("text")}>
            <PlusIcon /> إضافة فصل بالكتابة
          </button>
        </div>
      </div>

      <div className="card" style={{ overflow: "hidden" }}>
        <table className="data clickable">
          <thead>
            <tr>
              <th style={{ width: 48 }}>#</th>
              <th>الفصل</th>
              <th>تاريخ الإضافة</th>
              <th style={{ width: 220 }}>التقدّم</th>
              <th>الحالة</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {project.chapters.map((c, i) => {
              const status = chapterStatus(c);
              const approved = c.counts.approved ?? 0;
              return (
                <tr key={c.id} onClick={() => open(c)}>
                  <td className="muted">{i + 1}</td>
                  <td>
                    <bdi style={{ fontWeight: 600 }}>{c.title}</bdi>
                    {c.has_image && <span className="pill" style={{ marginInlineStart: 8 }}>من صورة</span>}
                  </td>
                  <td className="muted">{c.created_at ? dateOf(c.created_at) : "—"}</td>
                  <td>
                    <div className="bar" style={{ marginBottom: 6 }}>
                      <div style={{ width: `${c.total ? Math.round((approved / c.total) * 100) : 0}%` }} />
                    </div>
                    <span className="muted" style={{ fontSize: 12 }}>
                      معتمد {approved} من {c.total}
                    </span>
                  </td>
                  <td>
                    <span className={`pill ${status.cls}`}>{status.label}</span>
                  </td>
                  <td className="row-actions" onClick={(e) => e.stopPropagation()}>
                    <button className="btn ghost small" title="فتح في المحرر" onClick={() => open(c)}>
                      <EditIcon />
                    </button>
                    <button className="btn ghost small" title="حذف الفصل" onClick={() => setToDelete(c)}>
                      <TrashIcon />
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {!project.chapters.length && (
          <div className="empty">لا فصول بعد. أضف فصلاً بالكتابة أو ارفع ملفاً.</div>
        )}
      </div>

      {dialog === "text" && <TextChapterDialog projectId={project.id} onClose={() => setDialog(null)} />}
      {dialog === "upload" && projects.data && (
        <ImportDialog projects={projects.data} initialProject={project.id} onClose={() => setDialog(null)} />
      )}
      {toDelete && (
        <Modal title="حذف الفصل" onClose={() => setToDelete(null)}>
          <p>
            هل تريد حذف <bdi style={{ fontWeight: 700 }}>{toDelete.title}</bdi>؟
          </p>
          <p className="muted">
            سيختفي الفصل من التطبيق ومن الترجمة والإحصاءات، ويبقى سجلّ تعديلاته محفوظاً في قاعدة البيانات.
          </p>
          {remove.error && <div className="error-box">{remove.error.message}</div>}
          <div className="buttons">
            <button
              className="btn primary"
              style={{ background: "var(--red)", borderColor: "var(--red)" }}
              disabled={remove.isPending}
              onClick={() => remove.mutate(toDelete.id)}
            >
              حذف
            </button>
            <button className="btn" onClick={() => setToDelete(null)}>
              إلغاء
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
