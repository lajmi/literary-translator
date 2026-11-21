/** Typed client for the engine HTTP API (see engine/src/engine/api*.py). */
import { API_BASE } from "./config";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/** True when the request could not reach the engine at all (not an HTTP error). */
export function isOffline(err: unknown): boolean {
  return err instanceof TypeError || (err instanceof ApiError && err.status === 0);
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const get = <T>(path: string) => request<T>("GET", path);
export const post = <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {});
export const patch = <T>(path: string, body: unknown) => request<T>("PATCH", path, body);
export const del = (path: string) => request<void>("DELETE", path);

// --- types ---------------------------------------------------------------------

export type SegmentStatus = "pending" | "machine_draft" | "edited" | "approved" | "failed";

export interface Segment {
  id: number;
  chapter_id: number;
  position: number;
  kind: "heading" | "dialogue" | "narration";
  source_text: string;
  machine_text: string | null;
  final_text: string | null;
  status: SegmentStatus;
  error: string | null;
  glossary_warning: string[] | null;
  gender_warning: string[] | null;
}

export interface ChapterDetail {
  id: number;
  project_id: number;
  position: number;
  title: string;
  segment_count: number;
  has_image: boolean;
  segments: Segment[];
}

export interface ChapterProgress {
  id: number;
  position: number;
  title: string;
  total: number;
  counts: Partial<Record<SegmentStatus, number>>;
  approved: boolean;
  has_image: boolean;
  created_at: string; // UTC "YYYY-MM-DD HH:MM:SS"
}

export interface LastEdit {
  project_id: number;
  chapter_id: number;
  chapter_title: string;
  segment_id: number;
  at: string;
}

export interface ProjectSummary {
  id: number;
  title: string;
  original_title: string;
  author: string;
  created_at: string;
  chapters_total: number;
  chapters_approved: number;
  segments_total: number;
  segments_approved: number;
  status: "new" | "active" | "paused";
  last_edit: LastEdit | null;
  chapters: ChapterProgress[];
}

export interface ContinueInfo extends LastEdit {
  project_title: string;
  original_title: string;
  author: string;
  chapter_position: number;
  segments_total: number;
  segments_approved: number;
}

export interface Health {
  status: "ok" | "error";
  ollama: boolean;
  model: string;
  model_available: boolean;
  detail?: string;
}

export interface Revision {
  id: number;
  segment_id: number;
  before: string | null;
  after: string | null;
  created_at: string;
  source: "user" | "model";
  model: string | null;
}

export interface ContextEntry {
  type: "character" | "term";
  id: number;
  en: string;
  ar: string;
  gender?: string;
  category?: string;
  description?: string;
  forms: { en: string; ar: string }[];
}

export interface Suggestion {
  sid: string;
  type: string;
  en: string;
  ar: string;
  gender?: string;
}

export interface SegmentContext {
  segment_id: number;
  entries: ContextEntry[];
  style_rules: string[];
  suggestions: Suggestion[];
}

export interface Alias {
  en: string;
  ar: string;
}

export interface CharacterEntry {
  kind: "characters";
  id: number;
  project_id: number;
  name_en: string;
  name_ar: string;
  gender: "male" | "female" | "unknown";
  aliases: Alias[];
  description: string;
  first_chapter_id: number | null;
  status: "approved" | "suggested" | "rejected";
  notes: string;
}

export interface TermEntry {
  kind: "glossary";
  id: number;
  project_id: number;
  term_en: string;
  term_ar: string;
  category: "place" | "term" | "title" | "item" | "other";
  case_sensitive: boolean;
  notes: string;
  status: "approved" | "suggested" | "rejected";
  aliases: string[];
}

export interface PhraseEntry {
  kind: "phrasebook";
  id: number;
  project_id: number | null;
  phrase_en: string;
  phrase_ar: string;
  variants: string[];
  notes: string;
}

export interface StyleEntry {
  kind: "style";
  id: number;
  project_id: number | null;
  rule_ar: string;
  position: number;
}

export type MemoryKind = "characters" | "glossary" | "phrasebook" | "style";

export interface Summary {
  chapter_id: number;
  summary_ar: string;
  generated_by_model: string;
  created_at: string;
}

export interface EngineSettings {
  model: string;
  vision_model: string;
  num_ctx: number;
  context_budget: number;
  embed_model: string;
  example_threshold: number;
  ollama_url: string;
  db_path: string;
}

/** One NDJSON event of POST /chapters/{id}/translate (engine pipeline.Progress). */
export interface ProgressEvent {
  event: "start" | "token" | "segment" | "failed" | "group" | "done" | "memory" | "error";
  done?: number;
  failed?: number;
  total?: number;
  position?: number | null;
  text?: string;
  error?: string;
  detail?: string;
  warnings?: string[];
  gender?: string[];
  skipped?: boolean;
}

/** POST a request whose response is NDJSON, calling `onEvent` for each line. */
export async function streamNdjson(
  path: string,
  onEvent: (ev: ProgressEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_BASE}${path}`, { method: "POST", signal });
  if (!res.ok || !res.body) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, detail);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let nl: number;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, nl).trim();
      buffer = buffer.slice(nl + 1);
      if (line) onEvent(JSON.parse(line) as ProgressEvent);
    }
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer) as ProgressEvent);
}

export interface ChapterRow {
  number: number;
  id: number;
  title: string;
  source_type: "text" | "txt" | "docx" | "image" | "mixed" | null;
  pages: number;
  total: number;
  counts: Partial<Record<SegmentStatus, number>>;
  created_at: string;
  updated_at: string | null;
}

export interface TrashedChapter {
  id: number;
  project_id: number;
  title: string;
  deleted_at: string;
  days_left: number;
}

export interface SourcePage {
  page_no: number;
  original_name: string;
  method: "text" | "ocr";
  has_image: boolean;
}

/** One NDJSON event of POST /projects/{id}/chapters/import. */
export interface ImportEvent {
  event: "file" | "page" | "chapter" | "error" | "done";
  index?: number;
  total?: number;
  name?: string;
  page?: number;
  method?: string;
  id?: number;
  title?: string;
  segment_count?: number;
  detail?: string;
  chapters?: { id: number; title: string; segment_count: number }[];
}

/** POST JSON and read an NDJSON response line by line. */
export async function postNdjson<E>(path: string, body: unknown, onEvent: (ev: E) => void): Promise<void> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, detail);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let nl: number;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, nl).trim();
      buffer = buffer.slice(nl + 1);
      if (line) onEvent(JSON.parse(line) as E);
    }
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer) as E);
}

/** Text shown for a segment: the human final text, else the machine draft. */
export const displayed = (s: Segment): string => s.final_text ?? s.machine_text ?? "";

// --- learning from edits (Phase 5) -----------------------------------------------

export interface LearnedExample {
  segment_id: number;
  chapter_id: number;
  source: string;
  machine: string; // the draft the user started from
  final: string; // the approved text
}

/** A substitution the user made in several approved segments (never auto-approved). */
export interface Learned {
  id: number;
  project_id: number;
  /** "update": the edit changes an approved character/term form (target_*). */
  kind: "glossary" | "phrasebook" | "style" | "update";
  machine_ar: string;
  final_ar: string;
  en: string | null;
  count: number;
  status: "suggested" | "approved" | "rejected";
  examples: LearnedExample[];
  target_kind: "characters" | "glossary" | null;
  target_id: number | null;
  target_en: string | null;
  target_old: string | null; // approved Arabic form
  target_new: string | null; // proposed form
}

export type ExportFormat = "epub" | "docx" | "txt";
export type UnreviewedMode = "mark" | "plain" | "omit";

/** What an export wrote (or would write: GET …/export/preview). */
export interface ExportReport {
  path: string | null;
  file_name?: string;
  chapters: number;
  paragraphs: number;
  unreviewed: number;
  omitted: number;
  untranslated: number;
  first: number;
  last: number;
}

export type Range = [number, number]; // [start, end) in characters

export interface SearchHit {
  segment_id: number;
  chapter_id: number;
  chapter_number: number;
  chapter_title: string;
  position: number;
  kind: string;
  status: SegmentStatus;
  source: string;
  translation: string;
  source_marks: Range[];
  translation_marks: Range[];
}

export interface SearchResults {
  query: string;
  lang: "en" | "ar";
  total: number;
  hits: SearchHit[];
}

export interface ChapterStat {
  chapter_id: number;
  number: number;
  title: string;
  approved: number;
  unchanged: number;
  unchanged_share: number | null;
  edit_rate: number | null; // character edit distance / machine text length
}

export interface ProjectStats {
  chapters: ChapterStat[];
  approved: number;
  unchanged: number;
  unchanged_share: number | null;
}
