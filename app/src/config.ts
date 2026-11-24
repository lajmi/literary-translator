/**
 * The only place that knows where the engine lives.
 *
 * In the app, the Rust side starts the engine on a free port and tells us
 * (`engine_status`); `components/Boot` waits for it before anything is shown. In a
 * plain browser (vite dev) it is the engine you run yourself on port 8765;
 * `VITE_ENGINE_URL` overrides both.
 */
import { invoke, isTauri } from "@tauri-apps/api/core";

const OVERRIDE = import.meta.env.VITE_ENGINE_URL as string | undefined;
let base = OVERRIDE ?? "http://127.0.0.1:8765";

/** URL of the engine; it can change when the engine is restarted. */
export const apiBase = (): string => base;

export interface EngineStatus {
  state: "starting" | "ready" | "failed";
  url: string | null;
  message: string | null;
  managed: boolean; // the app runs the engine itself and can restart it
}

export async function engineStatus(): Promise<EngineStatus> {
  if (OVERRIDE || !isTauri()) return { state: "ready", url: base, message: null, managed: false };
  const status = await invoke<EngineStatus>("engine_status");
  if (status.url) base = status.url;
  return status;
}

export const restartEngine = (): Promise<void> => invoke("restart_engine");
export const openLogsFolder = (): Promise<void> => invoke("open_logs_folder");

/** Autosave delay after the last keystroke, and the retry delay when the engine is down. */
export const AUTOSAVE_IDLE_MS = 1500;
export const SAVE_RETRY_MS = 3000;
