/**
 * No-data-loss saving of segment edits.
 *
 * Each change is applied optimistically, recorded in localStorage, then sent
 * with PATCH /segments/{id}. Network errors and 5xx keep it queued and retry
 * every SAVE_RETRY_MS; only a successful save (or a 4xx, which retrying can't
 * fix) removes it. Queued edits survive a crash or restart and are re-sent on
 * the next start.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, patch, type ChapterDetail, type Segment, type SegmentStatus } from "../api";
import { SAVE_RETRY_MS } from "../config";

export interface SegmentChange {
  final_text?: string;
  status?: Extract<SegmentStatus, "machine_draft" | "edited" | "approved">;
}

interface Pending extends SegmentChange {
  chapterId: number;
}

const STORAGE_KEY = "literary-translator.pending-saves";

function load(): Record<number, Pending> {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}");
  } catch {
    return {};
  }
}

function persist(pending: Record<number, Pending>) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(pending));
}

/** Edits not yet saved by the engine (checked before replacing the library, where
 * their segment ids would mean something else). */
export const unsavedEdits = (): number => Object.keys(load()).length;

export function useSaveQueue() {
  const qc = useQueryClient();
  const pending = useRef<Record<number, Pending>>(load());
  const inFlight = useRef(new Set<number>());
  const [count, setCount] = useState(Object.keys(pending.current).length);
  const [offline, setOffline] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<number | undefined>(undefined);

  const applyLocally = useCallback(
    (segmentId: number, chapterId: number, change: SegmentChange) => {
      qc.setQueryData<ChapterDetail>(["chapter", chapterId], (ch) =>
        ch && {
          ...ch,
          segments: ch.segments.map((s) =>
            s.id !== segmentId
              ? s
              : {
                  ...s,
                  ...(change.final_text !== undefined ? { final_text: change.final_text } : {}),
                  status: change.status ?? (change.final_text !== undefined ? "edited" : s.status),
                },
          ),
        },
      );
    },
    [qc],
  );

  const flush = useCallback(async () => {
    window.clearTimeout(timer.current);
    let failed = false;
    for (const [key, change] of Object.entries(pending.current)) {
      const id = Number(key);
      if (inFlight.current.has(id)) continue;
      inFlight.current.add(id);
      const { chapterId, ...body } = change;
      try {
        const saved = await patch<Segment>(`/segments/${id}`, body);
        if (body.status === "approved") {
          // the engine learns from approvals in the background (suggestions, stats)
          window.setTimeout(() => {
            qc.invalidateQueries({ queryKey: ["learned"] });
            qc.invalidateQueries({ queryKey: ["stats"] });
          }, 1500);
        }
        // drop only if nothing newer was queued meanwhile
        if (pending.current[id] === change) delete pending.current[id];
        qc.setQueryData<ChapterDetail>(["chapter", chapterId], (ch) =>
          ch && pending.current[id] === undefined
            ? { ...ch, segments: ch.segments.map((s) => (s.id === id ? saved : s)) }
            : ch,
        );
        qc.invalidateQueries({ queryKey: ["revisions", id] });
        setOffline(false);
      } catch (err) {
        if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
          delete pending.current[id]; // invalid change: retrying can't help
          setError(err.message);
        } else {
          failed = true;
          setOffline(true);
        }
      } finally {
        inFlight.current.delete(id);
      }
    }
    persist(pending.current);
    setCount(Object.keys(pending.current).length);
    if (failed || Object.keys(pending.current).length) {
      timer.current = window.setTimeout(flush, SAVE_RETRY_MS);
    } else {
      qc.invalidateQueries({ queryKey: ["progress"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["continue"] });
    }
  }, [qc]);

  const save = useCallback(
    (segmentId: number, chapterId: number, change: SegmentChange) => {
      const merged: Pending = { ...pending.current[segmentId], ...change, chapterId };
      pending.current = { ...pending.current, [segmentId]: merged };
      persist(pending.current);
      setCount(Object.keys(pending.current).length);
      applyLocally(segmentId, chapterId, change);
      void flush();
    },
    [applyLocally, flush],
  );

  useEffect(() => {
    if (Object.keys(pending.current).length) void flush(); // edits left from last session
    return () => window.clearTimeout(timer.current);
  }, [flush]);

  /** Re-apply queued (unsaved) edits on top of freshly fetched segments. */
  const overlay = useCallback((segments: Segment[]): Segment[] => {
    return segments.map((s) => {
      const p = pending.current[s.id];
      if (!p) return s;
      return {
        ...s,
        ...(p.final_text !== undefined ? { final_text: p.final_text } : {}),
        status: p.status ?? (p.final_text !== undefined ? "edited" : s.status),
      };
    });
  }, []);

  const isPending = useCallback((id: number) => pending.current[id] !== undefined, []);

  return { save, pendingCount: count, offline, error, clearError: () => setError(null), overlay, isPending };
}
