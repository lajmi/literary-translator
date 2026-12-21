import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useNavigate } from "react-router";
import { del, get, post, type TranslationJob } from "../api";
import { useToast } from "../components/Toast";
import { tr } from "../i18n";

export const isActive = (j?: TranslationJob | null) => !!j && (j.state === "queued" || j.state === "running");

/** Chapter translations running in the engine. Polled every second while one runs. */
export function useTranslations() {
  return useQuery({
    queryKey: ["translations"],
    queryFn: () => get<TranslationJob[]>("/translations"),
    refetchInterval: (q) => (q.state.data?.some(isActive) ? 1000 : 10_000),
  });
}

/** The active (or last) translation of one chapter, with start and stop. */
export function useChapterTranslation(chapterId: number) {
  const qc = useQueryClient();
  const all = useTranslations();
  const job = all.data?.find((j) => j.chapter_id === chapterId);
  const refresh = () => qc.invalidateQueries({ queryKey: ["translations"] });
  const start = useMutation({
    mutationFn: (retranslate: boolean = false) =>
      post<TranslationJob>(`/chapters/${chapterId}/translation${retranslate ? "?retranslate=true" : ""}`),
    onSettled: refresh,
  });
  const stop = useMutation({ mutationFn: () => del(`/chapters/${chapterId}/translation`), onSettled: refresh });
  return { job, active: isActive(job), start, stop };
}

/**
 * Mounted once (Layout): as translations advance, the screens showing those chapters
 * are refreshed; when one ends, a toast says so, whichever page is open.
 */
export function useTranslationWatcher() {
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const { data } = useTranslations();
  const seen = useRef(new Map<number, { state: string; done: number }>());
  useEffect(() => {
    for (const j of data ?? []) {
      const before = seen.current.get(j.chapter_id);
      const progressed = before && (before.done !== j.done + j.failed || before.state !== j.state);
      if (progressed) {
        qc.invalidateQueries({ queryKey: ["chapter", j.chapter_id] });
        qc.invalidateQueries({ queryKey: ["chapters", j.project_id] });
        qc.invalidateQueries({ queryKey: ["projects"] });
      }
      if (before && isActive({ ...j, state: before.state as TranslationJob["state"] }) && !isActive(j)) {
        qc.invalidateQueries({ queryKey: ["continue"] });
        qc.invalidateQueries({ queryKey: ["context"] });
        qc.invalidateQueries({ queryKey: ["revisions"] });
        if (j.state === "done")
          toast({
            message: tr(
              `اكتملت ترجمة «${j.chapter_title}»${j.failed ? ` (تعذّر ${j.failed} مقطع)` : ""}`,
              `“${j.chapter_title}” is translated${j.failed ? ` (${j.failed} failed)` : ""}`,
            ),
            action: { label: tr("فتح", "Open"), run: () => navigate(`/editor/${j.project_id}/${j.chapter_id}`) },
          });
        else if (j.state === "failed") toast({ message: tr(`توقّفت ترجمة «${j.chapter_title}»: ${j.error ?? ""}`, `Translation of “${j.chapter_title}” stopped: ${j.error ?? ""}`) });
      }
      seen.current.set(j.chapter_id, { state: j.state, done: j.done + j.failed });
    }
  }, [data, qc, toast, navigate]);
}

/** "يُترجم 3/40" (animated) while ``job`` runs, else ``children`` (the usual status). */
export function TranslationPill({ job, children }: { job?: TranslationJob; children?: React.ReactNode }) {
  if (!isActive(job)) return <>{children}</>;
  const queued = job!.state === "queued";
  return (
    <span className={`pill translating ${queued ? "queued" : ""}`} title={queued ? tr("ينتظر انتهاء فصل آخر", "Waiting for another chapter") : tr("يُترجم الآن", "Translating now")}>
      <span className="spinner" aria-hidden />
      {queued ? tr("في الانتظار", "Queued") : `${tr("يُترجم", "Translating")} ${job!.done + job!.failed}/${job!.total}`}
    </span>
  );
}
