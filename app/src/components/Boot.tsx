import { useEffect, useState } from "react";
import { friendly } from "../api";
import { tr } from "../i18n";
import { engineStatus, openLogsFolder, restartEngine, type EngineStatus } from "../config";

const STARTING: EngineStatus = { state: "starting", url: null, message: null, managed: true };
const POLL_STARTING_MS = 150;
const POLL_RUNNING_MS = 5_000;

function EngineFailed({ message, onRestart }: { message: string | null; onRestart: () => void }) {
  const [logError, setLogError] = useState<string | null>(null);
  return (
    <div className="fullscreen">
      <div className="card fullscreen-card">
        <h1>{tr("توقّف محرّك الترجمة", "The translation engine stopped")}</h1>
        <p>
          {tr(
            "عملك محفوظ. أعد تشغيل المحرّك، وإن تكرّر التوقّف فافتح مجلد السجلات وأرسل ملف engine.log لمن يساعدك.",
            "Your work is saved. Restart the engine; if it keeps stopping, open the logs folder and send engine.log to whoever helps you.",
          )}
        </p>
        {message && <pre className="error-box ltr engine-error">{friendly(message.replace(/^error: /gm, ""))}</pre>}
        {logError && <div className="error-box">{logError}</div>}
        <div className="toolbar">
          <button className="btn primary" onClick={onRestart}>
            {tr("إعادة التشغيل", "Restart")}
          </button>
          <button className="btn" onClick={() => openLogsFolder().catch(() => setLogError(tr("لا توجد سجلات بعد.", "No logs yet.")))}>
            {tr("فتح مجلد السجلات", "Open logs folder")}
          </button>
        </div>
      </div>
    </div>
  );
}

/** Waits for the engine before showing the app, and watches it afterwards. If it
 * stops, the app stays mounted underneath, so nothing being typed is lost. */
export default function Boot({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<EngineStatus>(STARTING);
  const [started, setStarted] = useState(false);
  const [kick, setKick] = useState(0); // restart polling at once

  useEffect(() => {
    let timer: number | undefined;
    let cancelled = false;
    const poll = async () => {
      let next: EngineStatus;
      try {
        next = await engineStatus();
      } catch (err) {
        next = { state: "failed", url: null, message: String(err), managed: true };
      }
      if (cancelled) return;
      setStatus(next);
      if (next.state === "ready") setStarted(true);
      if (next.managed) timer = window.setTimeout(poll, next.state === "starting" ? POLL_STARTING_MS : POLL_RUNNING_MS);
    };
    void poll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [kick]);

  const restart = () => {
    setStatus(STARTING);
    restartEngine().finally(() => setKick((k) => k + 1));
  };

  return (
    <>
      {started && children}
      {status.state === "failed" && <EngineFailed message={status.message} onRestart={restart} />}
      {status.state === "starting" && (
        <div className="fullscreen">
          <div className="splash">
            <div className="brand-mark">{tr("م", "L")}</div>
            <div className="brand-name">{tr("مترجم أدبي", "Literary Translator")}</div>
            <p className="muted">{tr("يبدأ التشغيل…", "Starting…")}</p>
          </div>
        </div>
      )}
    </>
  );
}
