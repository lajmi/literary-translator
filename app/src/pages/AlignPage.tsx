import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { get, post } from "../api";
import { useToast } from "../components/Toast";
import { useChapterTranslation, useTranslations } from "../lib/translations";
import { useProjects } from "./ProjectsPage";
import { tr } from "../i18n";

/** GET /chapters/{id}/alignment */
interface Alignment {
  chapter_id: number;
  project_id: number;
  title: string;
  applied_at: string | null;
  drafts: number;
  paragraphs: number;
  rows: {
    segment_id: number;
    position: number;
    kind: string;
    source_text: string;
    machine_text: string | null;
    final_text: string | null;
    status: string;
    parts: string[];
    similarity: number | null;
    doubt: boolean;
  }[];
}

const lines = (text: string) => text.split("\n").filter((l) => l.trim());

/**
 * A chapter added with the user's own translation: their paragraphs lined up with
 * the English ones (using the machine drafts), to check and approve. Approving makes
 * their text each paragraph's approved translation, so the app learns from the
 * difference between its draft and theirs.
 */
export default function AlignPage() {
  const projectId = Number(useParams().projectId);
  const chapterId = Number(useParams().chapterId);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const project = useProjects().data?.find((p) => p.id === projectId);
  const { job, active } = useChapterTranslation(chapterId);
  const [skipWait, setSkipWait] = useState(false);
  const [texts, setTexts] = useState<string[] | null>(null); // the user's Arabic per row
  // Wait until the translation state is known: aligning before the drafts exist
  // falls back to lengths only. A new state (e.g. done) means new drafts: align again.
  const known = useTranslations().isSuccess;
  const ready = known && (!active || skipWait);

  const alignment = useQuery({
    queryKey: ["alignment", chapterId, job?.state ?? "none", skipWait],
    queryFn: () => get<Alignment>(`/chapters/${chapterId}/alignment`),
    enabled: ready,
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const data = alignment.data;
  // take a new alignment only while nothing was changed by hand
  const [touched, setTouched] = useState(false);
  useEffect(() => {
    if (data && !touched) setTexts(data.rows.map((r) => r.parts.join("\n")));
  }, [data, touched]);

  const edit = (i: number, value: string) => {
    setTouched(true);
    setTexts((t) => t && t.map((x, j) => (j === i ? value : x)));
  };
  /** Move the last line of row i to the start of row i + 1 (or the first line of
   * row i to the end of row i - 1). */
  const shift = (i: number, dir: 1 | -1) => {
    setTouched(true);
    setTexts((t) => {
      if (!t) return t;
      const out = [...t];
      const here = lines(out[i]);
      const there = lines(out[i + dir]);
      if (!here.length) return t;
      if (dir === 1) there.unshift(here.pop()!);
      else there.push(here.shift()!);
      out[i] = here.join("\n");
      out[i + dir] = there.join("\n");
      return out;
    });
  };

  const apply = useMutation({
    mutationFn: () =>
      post<{ approved: number; skipped: number }>(`/chapters/${chapterId}/alignment`, {
        rows: data!.rows.map((r, i) => ({ segment_id: r.segment_id, text: lines(texts![i]).join(" ") })),
      }),
    onSuccess: (res) => {
      for (const key of ["chapter", "chapters", "projects", "progress", "stats", "learned", "continue"]) {
        qc.invalidateQueries({ queryKey: [key] });
      }
      toast({
        message: tr(
          `اعتُمدت ترجمتك لـ${res.approved} مقطعاً. سيتعلّم البرنامج من الفرق بين مسودته وترجمتك.`,
          `Your translation of ${res.approved} sections is approved. The app will learn from the difference between its draft and your translation.`,
        ),
      });
      navigate(`/editor/${projectId}/${chapterId}`);
    },
  });

  const filled = texts?.filter((t) => t.trim()).length ?? 0;
  const doubts = data?.rows.filter((r) => r.doubt).length ?? 0;
  const withoutDraft = data ? data.rows.filter((r, i) => !r.machine_text && texts?.[i]?.trim()).length : 0;

  return (
    <div className="page">
      <nav className="crumbs">
        <Link to="/">{tr("المشاريع", "Projects")}</Link> › <Link to={`/projects/${projectId}`}>{project?.title ?? "…"}</Link> ›{" "}
        <span>{tr("مطابقة ترجمتك", "Match your translation")}</span>
      </nav>
      <h1 style={{ margin: "14px 0 6px" }}>
        {tr("مطابقة ترجمتك", "Match your translation")}: <bdi>{data?.title ?? job?.chapter_title ?? "…"}</bdi>
      </h1>
      <p className="muted" style={{ marginTop: 0 }}>
        {tr(
          "راجع أن كل فقرة من ترجمتك بجانب الفقرة الإنجليزية التي تقابلها، ثم اعتمدها. المسودة الآلية تظهر تحت النص الإنجليزي للمقارنة.",
          "Check that each paragraph of your translation sits next to the English paragraph it translates, then approve. The machine draft shows under the English for comparison.",
        )}
      </p>

      {active && !skipWait && (
        <div className="card align-wait">
          <span className="spinner" />
          <div style={{ flex: 1 }}>
            <strong>{tr("النموذج يترجم الفصل ليقارن مسودته بترجمتك", "The model is translating the chapter to compare its draft with yours")}</strong>
            <div className="muted">
              {job?.state === "queued"
                ? tr("في الانتظار", "Queued")
                : tr(`${job?.done ?? 0} من ${job?.total ?? "…"} مقطعاً`, `${job?.done ?? 0} of ${job?.total ?? "…"} sections`)}
              {" · "}
              {tr(
                "المطابقة أدقّ بعد انتهاء المسودات، وبدونها لا يتعلّم البرنامج من الفرق.",
                "Matching is more accurate once the drafts are done, and without them the app can’t learn from the difference.",
              )}
            </div>
            {job && job.total > 0 && (
              <div className="bar translating" style={{ marginTop: 8 }}>
                <span style={{ width: `${(100 * job.done) / job.total}%` }} />
              </div>
            )}
          </div>
          <button className="btn" onClick={() => setSkipWait(true)}>
            {tr("طابق الآن دون انتظار", "Match now without waiting")}
          </button>
        </div>
      )}

      {alignment.error && <div className="error-box">{alignment.error.message}</div>}
      {ready && !data && !alignment.error && <p className="muted">{tr("أطابق الفقرات…", "Matching paragraphs…")}</p>}

      {data && texts && (
        <>
          <div className="toolbar" style={{ margin: "8px 0 12px" }}>
            <span className="muted">
              {tr(
                `${data.rows.length} مقطعاً إنجليزياً · ${data.paragraphs} فقرة من ترجمتك`,
                `${data.rows.length} English sections · ${data.paragraphs} paragraphs of your translation`,
              )}
              {doubts > 0 && (
                <>
                  {" · "}
                  <span className="doubt-chip">{tr(`${doubts} للتحقّق`, `${doubts} to check`)}</span>
                </>
              )}
            </span>
            <span style={{ flex: 1 }} />
            {active && skipWait && <span className="muted">{tr("الترجمة الآلية مستمرة…", "Machine translation continues…")}</span>}
            <button
              className="btn small"
              onClick={() => {
                setTouched(false);
                setSkipWait(false);
                qc.invalidateQueries({ queryKey: ["alignment", chapterId] });
              }}
            >
              {tr("أعد المطابقة", "Match again")}
            </button>
          </div>
          {data.applied_at && (
            <div className="info-box">
              {tr(
                "اعتمدتَ هذه الترجمة من قبل؛ الاعتماد مجدداً يحدّث النصوص.",
                "You approved this translation before; approving again updates the texts.",
              )}
            </div>
          )}

          <div className="align-list">
            {data.rows.map((r, i) => (
              <div key={r.segment_id} className={`align-row ${r.doubt ? "doubt" : ""}`}>
                <span className="seg-num">{i + 1}</span>
                <div className="align-en">
                  <div className="ltr en">{r.source_text}</div>
                  <div className="align-draft">{r.machine_text ?? tr("— لم تُترجم آلياً بعد —", "— not machine-translated yet —")}</div>
                </div>
                <div className="align-ar">
                  <textarea
                    className="ar"
                    rows={Math.max(2, Math.ceil(texts[i].length / 70) + lines(texts[i]).length - 1)}
                    value={texts[i]}
                    placeholder={tr("بلا ترجمة: يبقى هذا المقطع كما هو", "No translation: this section stays as it is")}
                    aria-label={tr(`ترجمتك للمقطع ${i + 1}`, `Your translation of section ${i + 1}`)}
                    onChange={(e) => edit(i, e.target.value)}
                  />
                  <div className="align-tools">
                    {r.doubt && <span className="doubt-chip">{tr("تحقّق من هذه المطابقة", "Check this match")}</span>}
                    <span style={{ flex: 1 }} />
                    <button
                      className="btn small ghost"
                      title={tr("انقل أول فقرة إلى المقطع السابق", "Move the first paragraph to the previous section")}
                      disabled={i === 0 || !texts[i].trim()}
                      onClick={() => shift(i, -1)}
                    >
                      ↑ {tr("إلى السابق", "To previous")}
                    </button>
                    <button
                      className="btn small ghost"
                      title={tr("انقل آخر فقرة إلى المقطع التالي", "Move the last paragraph to the next section")}
                      disabled={i === data.rows.length - 1 || !texts[i].trim()}
                      onClick={() => shift(i, 1)}
                    >
                      ↓ {tr("إلى التالي", "To next")}
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="align-footer">
            {apply.error && <div className="error-box">{apply.error.message}</div>}
            {withoutDraft > 0 && (
              <p className="muted" style={{ margin: "0 0 8px" }}>
                {tr(
                  `${withoutDraft} مقطعاً بلا مسودة آلية: تُعتمد ترجمتك لها وتُستعمل أمثلةً، لكن لا يُتعلَّم منها فرق.`,
                  `${withoutDraft} sections have no machine draft: your translation is approved and used as examples, but no difference is learned from them.`,
                )}
              </p>
            )}
            <button className="btn primary" disabled={!filled || apply.isPending} onClick={() => apply.mutate()}>
              {apply.isPending
                ? tr("جارٍ الاعتماد…", "Approving…")
                : tr(`اعتماد ترجمتي (${filled} مقطعاً)`, `Approve my translation (${filled} sections)`)}
            </button>
            <Link to={`/editor/${projectId}/${chapterId}`} className="btn">
              {tr("لاحقاً", "Later")}
            </Link>
          </div>
        </>
      )}
    </div>
  );
}
