import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { openUrl } from "@tauri-apps/plugin-opener";
import { useEffect, useRef } from "react";
import { del, get, post, type OllamaInstall, type OllamaStatus } from "../api";
import { bytes } from "../lib/format";
import { inTauri } from "../lib/files";
import { tr } from "../i18n";

export const OLLAMA_DOWNLOAD = "https://ollama.com/download";

/** Ollama's state. Polled quickly while it is missing, so the screen moves on by
 * itself once the user has started it. */
export function useOllama(intervalMs = 30_000) {
  return useQuery({
    queryKey: ["ollama"],
    queryFn: () => get<OllamaStatus>("/ollama"),
    refetchInterval: (q) => (q.state.data?.running === false ? 5_000 : intervalMs),
  });
}

export function openDownloadPage() {
  if (inTauri()) void openUrl(OLLAMA_DOWNLOAD);
  else window.open(OLLAMA_DOWNLOAD, "_blank", "noopener");
}

const INSTALLING = new Set<OllamaInstall["state"]>(["downloading", "verifying", "installing", "starting"]);

/** The engine downloads Ollama's official installer, checks it and runs it (Windows). */
function useOllamaInstall(enabled: boolean) {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["ollama-install"],
    queryFn: () => get<OllamaInstall>("/ollama/install"),
    enabled,
    refetchInterval: (q) => (q.state.data && INSTALLING.has(q.state.data.state) ? 700 : false),
  });
  const state = query.data?.state;
  const before = useRef(state);
  useEffect(() => {
    if (state !== before.current && (state === "done" || state === "failed")) {
      qc.invalidateQueries({ queryKey: ["ollama"] });
      qc.invalidateQueries({ queryKey: ["health"] });
    }
    before.current = state;
  }, [state, qc]);
  const refresh = () => qc.invalidateQueries({ queryKey: ["ollama-install"] });
  const start = useMutation({ mutationFn: () => post<OllamaInstall>("/ollama/install", {}), onSettled: refresh });
  const cancel = useMutation({ mutationFn: () => del("/ollama/install"), onSettled: refresh });
  return { install: query.data, start, cancel };
}

const step = (state: OllamaInstall["state"]): string | undefined =>
  (({
    verifying: tr("يتحقّق من أن الملف صادر عن Ollama ولم يتغيّر…", "Checking that the file comes from Ollama and is unchanged…"),
    installing: tr(
      "يثبّت Ollama… قد تظهر نافذة التثبيت الخاصة به، فلا تغلقها.",
      "Installing Ollama… its installer window may appear; don’t close it.",
    ),
    starting: tr("يشغّل Ollama لأول مرة…", "Starting Ollama for the first time…"),
    done: tr("ثُبّت Ollama ويعمل الآن.", "Ollama is installed and running."),
  }) as Partial<Record<OllamaInstall["state"], string>>)[state];

function InstallOllama({ install, start, cancel }: ReturnType<typeof useOllamaInstall> & { install: OllamaInstall }) {
  const busy = INSTALLING.has(install.state);
  const failed = install.state === "failed" ? install.error : start.error ? String(start.error.message) : null;
  return (
    <div className="card" style={{ padding: 14, marginTop: 12 }}>
      {install.state === "downloading" ? (
        <div className="pull">
          <div className="bar" role="progressbar" aria-valuenow={install.percent} aria-valuemin={0} aria-valuemax={100}>
            <div style={{ width: `${install.percent}%` }} />
          </div>
          <span className="pull-text">
            {install.completed ? (
              <bdi className="ltr">{install.percent.toFixed(0)}% · {bytes(install.completed)} / {bytes(install.total)}</bdi>
            ) : tr("يبدأ التنزيل…", "Starting the download…")}
          </span>
          <button className="btn small" onClick={() => cancel.mutate()}>{tr("إيقاف", "Stop")}</button>
        </div>
      ) : busy || install.state === "done" ? (
        <p style={{ margin: 0 }}>{step(install.state)}</p>
      ) : (
        <>
          {failed ? (
            <p style={{ marginTop: 0, color: "var(--red)" }}>
              {tr("تعذّر تثبيت Ollama:", "Could not install Ollama:")} <bdi className="ltr">{failed}</bdi>
            </p>
          ) : install.state === "cancelled" || install.completed > 0 ? (
            <p style={{ marginTop: 0 }} className="muted">
              {tr("أُوقف التنزيل؛ يُستأنف من حيث توقف.", "Download paused; it resumes where it stopped.")}
            </p>
          ) : null}
          <button className="btn primary" onClick={() => start.mutate()} disabled={start.isPending}>
            {failed
              ? tr("حاول مجددًا", "Try again")
              : install.state === "cancelled"
                ? tr("متابعة التنزيل", "Resume download")
                : tr("ثبّت Ollama تلقائيًا", "Install Ollama automatically")}{" "}
            <bdi className="ltr" style={{ fontSize: 12, opacity: 0.85 }}>(≈ {bytes(install.total)})</bdi>
          </button>
          <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>
            {tr(
              "يُنزَّل برنامج التثبيت الرسمي من صفحة Ollama على GitHub، ويُتحقَّق من توقيعه قبل تشغيله. لا يُرسَل أي نص من رواياتك.",
              "The official installer is downloaded from Ollama’s GitHub page and its signature is checked before it runs. No text from your novels is sent.",
            )}
          </p>
        </>
      )}
    </div>
  );
}

/** Explains how to install or start Ollama (first run, and on start when missing). */
export function OllamaMissing({ status, checking, onCheck }: { status?: OllamaStatus; checking: boolean; onCheck: () => void }) {
  const installed = !!status?.binary;
  const windows = navigator.userAgent.includes("Windows");
  const installer = useOllamaInstall(windows && !!status && !installed);
  const offer = !installed && installer.install?.supported ? installer.install : undefined;
  return (
    <div>
      <p>
        {installed
          ? tr("Ollama مثبّت على جهازك لكنه لا يعمل الآن.", "Ollama is installed on your computer but is not running now.")
          : tr(
              "يحتاج مترجم أدبي إلى برنامج Ollama المجاني: هو الذي يشغّل نموذج الترجمة على جهازك، دون إرسال أي نص إلى الإنترنت.",
              "Literary Translator needs the free Ollama program: it runs the translation model on your computer, without sending any text to the internet.",
            )}
      </p>
      {offer ? <InstallOllama {...installer} install={offer} /> : null}
      {offer ? <p style={{ marginTop: 16 }}>{tr("أو ثبّته بنفسك:", "Or install it yourself:")}</p> : null}
      {installed ? (
        <ol className="steps">
          <li>
            {windows
              ? tr(
                  "افتح Ollama من قائمة «ابدأ»، وانتظر ظهور أيقونته بجانب الساعة.",
                  "Open Ollama from the Start menu and wait for its icon next to the clock.",
                )
              : tr(
                  "شغّل خدمة Ollama، أو أعد تشغيل الحاسوب: تبدأ الخدمة تلقائيًا بعد التثبيت.",
                  "Start the Ollama service, or restart the computer: the service starts by itself after installation.",
                )}
          </li>
          <li>{tr("ارجع إلى هنا؛ سنتحقّق تلقائيًا كل بضع ثوانٍ.", "Come back here; we check again every few seconds.")}</li>
        </ol>
      ) : (
        <ol className="steps">
          <li>
            {tr("افتح صفحة التنزيل الرسمية واتّبع تعليمات نظامك", "Open the official download page and follow the instructions for your system")} (
            {windows ? tr("Windows: نزّل OllamaSetup.exe وشغّله", "Windows: download OllamaSetup.exe and run it") : "Linux"}).
          </li>
          <li>{tr("بعد التثبيت شغّل Ollama ثم ارجع إلى هنا.", "After installing, start Ollama and come back here.")}</li>
          <li>{tr("اضغط «تحقّق مجددًا».", "Click “Check again”.")}</li>
        </ol>
      )}
      <div className="toolbar" style={{ marginTop: 14 }}>
        <button className={offer ? "btn" : "btn primary"} onClick={onCheck} disabled={checking}>
          {checking ? tr("يتحقّق…", "Checking…") : tr("تحقّق مجددًا", "Check again")}
        </button>
        <button className="btn" onClick={openDownloadPage}>
          {tr("صفحة تنزيل Ollama", "Ollama download page")} <bdi className="ltr muted" style={{ fontSize: 12 }}>ollama.com</bdi>
        </button>
      </div>
    </div>
  );
}
