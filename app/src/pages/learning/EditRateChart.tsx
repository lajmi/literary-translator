import { useQuery } from "@tanstack/react-query";
import { get, type ProjectStats } from "../../api";

const W = 1000;
const H = 230;
const PAD = { top: 12, right: 24, bottom: 30, left: 52 };

const pct = (x: number) => `${+(x * 100).toFixed(x < 0.1 ? 1 : 0)}%`;

/** Smallest of 5/10/20/25/50/100 % at or above `max`, for the y axis. */
function niceMax(max: number): number {
  for (const step of [0.05, 0.1, 0.2, 0.25, 0.5, 1]) if (max <= step) return step;
  return Math.ceil(max);
}

/** Edit rate per chapter (character edits / machine text length of approved
 * segments). Chapter 1 sits on the right, following the Arabic reading order;
 * a falling line means the translator is learning from the edits. */
export default function EditRateChart({ projectId }: { projectId: number }) {
  const stats = useQuery({
    queryKey: ["stats", projectId],
    queryFn: () => get<ProjectStats>(`/projects/${projectId}/stats`),
  });
  const chapters = stats.data?.chapters ?? [];
  const points = chapters.filter((c) => c.edit_rate !== null);
  if (!stats.data || !chapters.length) return null;

  const top = niceMax(Math.max(0.05, ...points.map((p) => p.edit_rate!)));
  const n = chapters.length;
  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  // RTL: chapter 1 on the right
  const x = (number: number) => PAD.left + (n === 1 ? plotW / 2 : ((n - number) / (n - 1)) * plotW);
  const y = (rate: number) => PAD.top + plotH - (rate / top) * plotH;
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(p.number)},${y(p.edit_rate!)}`).join(" ");
  const ticks = [0, top / 2, top];
  const share = stats.data.unchanged_share;
  const labelEvery = Math.ceil(n / 12);

  return (
    <div className="card edit-chart">
      <h4>نسبة التعديل لكل فصل</h4>
      <p className="muted" style={{ fontSize: 13, margin: 0 }}>
        كم غيّرتَ من الترجمة الآلية قبل اعتمادها (بالحروف). انخفاض الخط يعني أن المترجم يتعلّم من تعديلاتك.
        {share !== null && <> · اعتُمد {pct(share)} من المقاطع دون أي تعديل.</>}
      </p>
      {points.length === 0 ? (
        <p className="muted" style={{ marginBottom: 0 }}>يظهر الرسم بعد اعتماد أول المقاطع المترجمة آلياً.</p>
      ) : (
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="نسبة التعديل لكل فصل">
          {ticks.map((t) => (
            <g key={t}>
              <line className={t ? "grid" : "axis"} x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} />
              <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" direction="ltr">
                {pct(t)}
              </text>
            </g>
          ))}
          {chapters.map((c) =>
            c.number % labelEvery === 0 || c.number === 1 ? (
              <text key={c.chapter_id} x={x(c.number)} y={H - 10} textAnchor="middle">
                {c.number}
              </text>
            ) : null,
          )}
          <path className="line" d={path} />
          {points.map((p) => (
            <circle key={p.chapter_id} className="dot" cx={x(p.number)} cy={y(p.edit_rate!)} r={4}>
              <title>
                {`الفصل ${p.number}: ${p.title} — تعديل ${pct(p.edit_rate!)}، ${p.unchanged} من ${p.approved} دون تعديل`}
              </title>
            </circle>
          ))}
        </svg>
      )}
    </div>
  );
}
