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
import { tr } from "../i18n";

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
    return tr(
      "لا يوجد إصدار منشور يدعم التحديث التلقائي بعد. ستظهر التحديثات هنا بعد نشر الإصدار القادم.",
      "No published release supports automatic updates yet. Updates will show here once the next release is published.",
    );
  }
  if (/dns|connect|network|timed? ?out|offline/i.test(raw)) {
    return tr("تعذّر الاتصال بالإنترنت. تحقّق من الاتصال ثم حاول مجدداً.", "Could not connect to the internet. Check the connection and try again.");
  }
  return tr(`تعذّر التحقق من التحديثات: ${raw}`, `Could not check for updates: ${raw}`);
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
      setPhase({ kind: "error", message: tr(
          "تُترجَم فصول الآن. أوقف الترجمة أو انتظر انتهاءها، ثم ثبّت التحديث.",
          "Chapters are being translated. Stop the translation or wait for it to finish, then install the update.",
        ), });
      return;
    }
    if (unsavedEdits() > 0) {
      setPhase({ kind: "error", message: tr(
          "بعض تعديلاتك لم تُحفظ بعد في المحرّك. انتظر حتى تُحفظ، ثم ثبّت التحديث.",
          "Some of your edits are not saved in the engine yet. Wait until they are saved, then install the update.",
        ), });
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
      setPhase({ kind: "error", message: tr(
          `تعذّر التحديث: ${String(err)}. أعد تشغيل التطبيق ثم حاول مجدداً.`,
          `The update failed: ${String(err)}. Restart the app and try again.`,
        ), });
    }
  };

  if (!inTauri()) return null;
  return (
    <div className="card update-card">
      <h4 style={{ margin: "0 0 6px" }}>{tr("التحديثات", "Updates")}</h4>
      <p className="muted" style={{ margin: "0 0 10px", fontSize: 13 }}>
        {tr(
          "لا يتصل التطبيق بالإنترنت للبحث عن تحديث إلا حين تضغط الزر. لا يُرسَل أي نص من رواياتك.",
          "The app only goes online to look for an update when you click the button. No text from your novels is sent.",
        )}
      </p>

      {phase.kind === "latest" && <p>
          {tr("لديك أحدث إصدار", "You have the latest version")}
          {current ? ` (${current})` : ""}.
        </p>}
      {phase.kind === "error" && <div className="error-box">{phase.message}</div>}

      {(phase.kind === "available" || phase.kind === "downloading") && (
        <div className="update-found">
          <strong>
            {tr("يتوفّر الإصدار", "Version")} <bdi className="ltr">{phase.update.version}</bdi> {tr("", "is available")}
          </strong>
          <span className="muted"> ({tr("لديك", "you have")} {phase.update.currentVersion})</span>
          {phase.update.body && <pre className="update-notes">{phase.update.body}</pre>}
        </div>
      )}
      {phase.kind === "downloading" && (
        <div style={{ margin: "8px 0" }}>
          <div className="bar translating">
            <span style={{ width: phase.total ? `${(100 * phase.done) / phase.total}%` : "30%" }} />
          </div>
          <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
            {tr("تنزيل", "Downloading")} {MB(phase.done)}
            {phase.total ? ` ${tr("من", "of")} ${MB(phase.total)}` : ""} {tr("م.ب", "MB")}
          </div>
        </div>
      )}
      {phase.kind === "installing" && (
        <p>
          <span className="spinner" />{" "}
          {tr("جارٍ التثبيت… سيُعاد تشغيل التطبيق تلقائياً.", "Installing… the app will restart by itself.")}
        </p>
      )}

      <div className="toolbar">
        {phase.kind === "available" && !manual && (
          <button className="btn primary" onClick={() => install(phase.update)}>
            {tr("تنزيل وتثبيت", "Download and install")}
          </button>
        )}
        {phase.kind === "available" && manual && (
          <button className="btn primary" onClick={() => openUrl(RELEASES_URL)}>
            {tr("فتح صفحة التنزيل", "Open the download page")}
          </button>
        )}
        {(phase.kind === "idle" || phase.kind === "latest" || phase.kind === "error") && (
          <button className="btn" onClick={lookup}>
            {tr("التحقق من وجود تحديث", "Check for updates")}
          </button>
        )}
        {phase.kind === "checking" && (
          <button className="btn" disabled>
            <span className="spinner" /> {tr("جارٍ التحقق…", "Checking…")}
          </button>
        )}
      </div>
      {phase.kind === "available" && manual === "deb" && (
        <p className="muted" style={{ fontSize: 12 }}>
          {tr(
            "ثبّتَّ التطبيق بحزمة ‎.deb؛ نزّل الحزمة الجديدة وثبّتها (بياناتك تبقى كما هي).",
            "You installed the app from a .deb package; download the new package and install it (your data stays as it is).",
          )}
        </p>
      )}
      {phase.kind === "available" && manual === "dev" && (
        <p className="muted" style={{ fontSize: 12 }}>{tr("نسخة تطوير: لا تُحدَّث نفسها.", "Development build: it does not update itself.")}</p>
      )}
    </div>
  );
}
