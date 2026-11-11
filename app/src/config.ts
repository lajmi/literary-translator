/**
 * The only place that knows where the engine lives.
 *
 * Development: the engine runs separately (`uv run engine serve`, 127.0.0.1:8765).
 * Phase 7 will start it as a Tauri sidecar; only this module should change then.
 * `VITE_ENGINE_URL` can override it (e.g. another port while testing).
 */
export const API_BASE: string =
  (import.meta.env.VITE_ENGINE_URL as string | undefined) ?? "http://127.0.0.1:8765";

/** Autosave delay after the last keystroke, and the retry delay when the engine is down. */
export const AUTOSAVE_IDLE_MS = 1500;
export const SAVE_RETRY_MS = 3000;
