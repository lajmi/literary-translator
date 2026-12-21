/**
 * "Check for updates" (Settings → About). The app contacts the update server only
 * when the user clicks: it fetches latest.json from the GitHub releases (no
 * manuscript text, no identifiers; just the request). Updates are signed; the
 * updater refuses a file whose signature doesn't match the key built into the app.
 */
import { invoke } from "@tauri-apps/api/core";
import { openUrl } from "@tauri-apps/plugin-opener";
import { relaunch } from "@tauri-apps/plugin-process";
import { check, type Update } from "@tauri-apps/plugin-updater";
import { useState } from "react";
import { inTauri } from "../lib/files";
import { unsavedEdits } from "../lib/saveQueue";
import { isActive, useTranslations } from "../lib/translations";

export const RELEASES_URL = "https://github.com/lajmi/literary-translator/releases/latest";

type Phase =
  | { kind: "idle" }
  | { kind: "checking" }
  | { kind: "latest" }
  | { kind: "available"; update: Update }
  | { kind: "downloading"; update: Update; done: number; total: number | null }
  | { kind: "installing" }
  | { kind: "error"; message: string };

/** The updater's English errors, in words the user can act on. */
function checkError(raw: string): string {
  if (/valid release JSON|404/i.test(raw)) {
    // no published release with latest.json yet (or the release has no updater files)
    return "لا يوجد إصدار منشور يدعم التحديث التلقائي بعد. ستظهر التحديثات هنا بعد نشر الإصدار القادم.";
  }
  if (/dns|connect|network|timed? ?out|offline/i.test(raw)) {
    return "تعذّر الاتصال بالإنترنت. تحقّق من الاتصال ثم حاول مجدداً.";
  }
  return `تعذّر التحقق من التحديثات: ${raw}`;
}

const MB = (n: number) => (n / 1_048_576).toFixed(1);

/** null: this install can update itself; "deb" / "dev": it can't (see update.rs). */
async function support(): Promise<string | null> {
  try {
    await invoke("update_support");
    return null;
  } catch (reason) {
    return String(reason);
  }
}

export default function AppUpdate({ current }: { current?: string }) {
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [manual, setManual] = useState<string | null>(null); // why it can't self-update
  const busy = useTranslations().data?.some(isActive) ?? false;

  const lookup = async () => {
    setPhase({ kind: "checking" });
    setManual(await support());
    try {
      const update = await check({ timeout: 30_000 });
      setPhase(update ? { kind: "available", update } : { kind: "latest" });
    } catch (err) {
      setPhase({ kind: "error", message: checkError(String(err)) });
    }
  };

  const install = async (update: Update) => {
    if (busy) {
      setPhase({ kind: "error", message: "تُترجَم فصول الآن. أوقف الترجمة أو انتظر انتهاءها، ثم ثبّت التحديث." });
      return;
    }
    if (unsavedEdits() > 0) {
      setPhase({ kind: "error", message: "بعض تعديلاتك لم تُحفظ بعد في المحرّك. انتظر حتى تُحفظ، ثم ثبّت التحديث." });
      return;
    }
    let done = 0;
    let total: number | null = null;
    try {
      setPhase({ kind: "downloading", update, done, total });
      await update.download((ev) => {
        if (ev.event === "Started") total = ev.data.contentLength ?? null;
        if (ev.event === "Progress") done += ev.data.chunkLength;
        setPhase({ kind: "downloading", update, done, total });
      });
      setPhase({ kind: "installing" });
      await invoke("stop_engine_for_update"); // its files are replaced too
      await update.install(); // Windows: the installer closes the app itself
      await relaunch();
    } catch (err) {
      setPhase({ kind: "error", message: `تعذّر التحديث: ${String(err)}. أعد تشغيل التطبيق ثم حاول مجدداً.` });
    }
  };

  if (!inTauri()) return null;
  return (
    <div className="card update-card">
      <h4 style={{ margin: "0 0 6px" }}>التحديثات</h4>
      <p className="muted" style={{ margin: "0 0 10px", fontSize: 13 }}>
        لا يتصل التطبيق بالإنترنت للبحث عن تحديث إلا حين تضغط الزر. لا يُرسَل أي نص من رواياتك.
      </p>

      {phase.kind === "latest" && <p>لديك أحدث إصدار{current ? ` (${current})` : ""}.</p>}
      {phase.kind === "error" && <div className="error-box">{phase.message}</div>}

      {(phase.kind === "available" || phase.kind === "downloading") && (
        <div className="update-found">
          <strong>
            يتوفّر الإصدار <bdi className="ltr">{phase.update.version}</bdi>
          </strong>
          <span className="muted"> (لديك {phase.update.currentVersion})</span>
          {phase.update.body && <pre className="update-notes">{phase.update.body}</pre>}
        </div>
      )}
      {phase.kind === "downloading" && (
        <div style={{ margin: "8px 0" }}>
          <div className="bar translating">
            <span style={{ width: phase.total ? `${(100 * phase.done) / phase.total}%` : "30%" }} />
          </div>
          <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
            تنزيل {MB(phase.done)}
            {phase.total ? ` من ${MB(phase.total)}` : ""} م.ب
          </div>
        </div>
      )}
      {phase.kind === "installing" && (
        <p>
          <span className="spinner" /> جارٍ التثبيت… سيُعاد تشغيل التطبيق تلقائياً.
        </p>
      )}

      <div className="toolbar">
        {phase.kind === "available" && !manual && (
          <button className="btn primary" onClick={() => install(phase.update)}>
            تنزيل وتثبيت
          </button>
        )}
        {phase.kind === "available" && manual && (
          <button className="btn primary" onClick={() => openUrl(RELEASES_URL)}>
            فتح صفحة التنزيل
          </button>
        )}
        {(phase.kind === "idle" || phase.kind === "latest" || phase.kind === "error") && (
          <button className="btn" onClick={lookup}>
            التحقق من وجود تحديث
          </button>
        )}
        {phase.kind === "checking" && (
          <button className="btn" disabled>
            <span className="spinner" /> جارٍ التحقق…
          </button>
        )}
      </div>
      {phase.kind === "available" && manual === "deb" && (
        <p className="muted" style={{ fontSize: 12 }}>
          ثبّتَّ التطبيق بحزمة ‎.deb؛ نزّل الحزمة الجديدة وثبّتها (بياناتك تبقى كما هي).
        </p>
      )}
      {phase.kind === "available" && manual === "dev" && (
        <p className="muted" style={{ fontSize: 12 }}>نسخة تطوير: لا تُحدَّث نفسها.</p>
      )}
    </div>
  );
}
