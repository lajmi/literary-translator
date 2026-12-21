import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { get, type Range, type SearchHit, type SearchResults } from "../../api";
import { tr } from "../../i18n";

export const MIN_QUERY = 2;

/** The query after the user stopped typing for ``delay`` ms. */
function useDebounced(value: string, delay = 250): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(t);
  }, [value, delay]);
  return debounced;
}

/** Full-text search of a project (English → source, Arabic → translation). */
export function useSearch(projectId: number, query: string) {
  const q = useDebounced(query.trim());
  return useQuery({
    queryKey: ["search", projectId, q],
    queryFn: () => get<SearchResults>(`/projects/${projectId}/search?q=${encodeURIComponent(q)}&limit=100`),
    enabled: q.length >= MIN_QUERY,
    placeholderData: (prev) => prev,
    staleTime: 5_000,
  });
}

/** Up to ``width`` characters on each side of the first mark (cut between
 * words), with the marks shifted. */
export function snippet(text: string, marks: Range[], width = 70): { text: string; marks: Range[] } {
  const flat = text.replace(/\s/g, " ");
  if (!marks.length || flat.length <= 2 * width) return { text: flat, marks };
  let start = Math.max(0, marks[0][0] - width);
  let end = Math.min(flat.length, marks[0][1] + width);
  if (start > 0) {
    const space = flat.indexOf(" ", start); // don't cut a word
    if (space !== -1 && space < marks[0][0]) start = space + 1;
  }
  if (end < flat.length) {
    const space = flat.lastIndexOf(" ", end);
    if (space > marks[0][1]) end = space;
  }
  const pre = start ? "… " : "";
  const shift = pre.length - start;
  const inside = marks
    .filter(([a, b]) => a >= start && b <= end)
    .map(([a, b]) => [a + shift, b + shift] as Range);
  return { text: pre + flat.slice(start, end) + (end < flat.length ? " …" : ""), marks: inside };
}

/** ``text`` with the ranges wrapped in <mark>. */
export function Marked({ text, marks }: { text: string; marks: Range[] }) {
  const out: React.ReactNode[] = [];
  let at = 0;
  marks.forEach(([a, b], i) => {
    out.push(text.slice(at, a), <mark key={i}>{text.slice(a, b)}</mark>);
    at = b;
  });
  out.push(text.slice(at));
  return <>{out}</>;
}

function HitRow({ hit, lang, compact, onOpen }: { hit: SearchHit; lang: "en" | "ar"; compact?: boolean; onOpen: () => void }) {
  const en = snippet(hit.source, hit.source_marks, compact ? 45 : 90);
  const ar = snippet(hit.translation, hit.translation_marks, compact ? 45 : 90);
  return (
    <button className="search-hit" onClick={onOpen}>
      <span className="search-where">
        {tr("الفصل", "Chapter")} {hit.chapter_number} · {tr("المقطع", "Section")} {hit.position + 1}
      </span>
      {lang === "ar" || !compact ? (
        <span className="search-ar">{ar.text ? <Marked {...ar} /> : <span className="muted">{tr("لم يُترجم بعد", "Not translated yet")}</span>}</span>
      ) : null}
      {lang === "en" || !compact ? (
        <span className="search-en ltr en">
          <Marked {...en} />
        </span>
      ) : null}
    </button>
  );
}

/** Results of ``query`` in a project; a click opens the editor at that segment. */
export default function SearchResultsList({
  projectId,
  query,
  compact,
  onOpen,
}: {
  projectId: number;
  query: string;
  compact?: boolean;
  onOpen?: () => void;
}) {
  const navigate = useNavigate();
  const results = useSearch(projectId, query);
  if (query.trim().length < MIN_QUERY) return null;
  const data = results.data;
  return (
    <div className={`search-results ${compact ? "compact" : ""}`}>
      <div className="search-summary muted">
        {results.isFetching && !data
          ? "…"
          : data
            ? data.total === 0
              ? tr("لا نتائج.", "No results.")
              : tr(
                  `${data.total} نتيجة في ${data.lang === "en" ? "النص الإنجليزي" : "الترجمة العربية"}`,
                  `${data.total} ${data.total === 1 ? "result" : "results"} in the ${data.lang === "en" ? "English text" : "Arabic translation"}`,
                ) + (data.hits.length < data.total ? tr(` (أول ${data.hits.length})`, ` (first ${data.hits.length})`) : "")
            : ""}
      </div>
      {results.error && <div className="error-box">{results.error.message}</div>}
      {data?.hits.map((hit) => (
        <HitRow
          key={hit.segment_id}
          hit={hit}
          lang={data.lang}
          compact={compact}
          onOpen={() => {
            onOpen?.();
            navigate(`/editor/${projectId}/${hit.chapter_id}?s=${hit.segment_id}&q=${encodeURIComponent(query)}`);
          }}
        />
      ))}
    </div>
  );
}
