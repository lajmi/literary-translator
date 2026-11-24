import { useQuery } from "@tanstack/react-query";
import { openUrl } from "@tauri-apps/plugin-opener";
import { get, type OllamaStatus } from "../api";
import { inTauri } from "../lib/files";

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

/** Explains how to install or start Ollama (first run, and on start when missing). */
export function OllamaMissing({ status, checking, onCheck }: { status?: OllamaStatus; checking: boolean; onCheck: () => void }) {
  const installed = !!status?.binary;
  const windows = navigator.userAgent.includes("Windows");
  return (
    <div>
      <p>
        {installed
          ? "Ollama مثبّت على جهازك لكنه لا يعمل الآن."
          : "يحتاج مترجم أدبي إلى برنامج Ollama المجاني: هو الذي يشغّل نموذج الترجمة على جهازك، دون إرسال أي نص إلى الإنترنت."}
      </p>
      {installed ? (
        <ol className="steps">
          <li>
            {windows
              ? "افتح Ollama من قائمة «ابدأ»، وانتظر ظهور أيقونته بجانب الساعة."
              : "شغّل خدمة Ollama، أو أعد تشغيل الحاسوب: تبدأ الخدمة تلقائيًا بعد التثبيت."}
          </li>
          <li>ارجع إلى هنا؛ سنتحقّق تلقائيًا كل بضع ثوانٍ.</li>
        </ol>
      ) : (
        <ol className="steps">
          <li>افتح صفحة التنزيل الرسمية واتّبع تعليمات نظامك ({windows ? "Windows: نزّل OllamaSetup.exe وشغّله" : "Linux"}).</li>
          <li>بعد التثبيت شغّل Ollama ثم ارجع إلى هنا.</li>
          <li>اضغط «تحقّق مجددًا».</li>
        </ol>
      )}
      <div className="toolbar" style={{ marginTop: 14 }}>
        <button className="btn primary" onClick={onCheck} disabled={checking}>
          {checking ? "يتحقّق…" : "تحقّق مجددًا"}
        </button>
        <button className="btn" onClick={openDownloadPage}>
          صفحة تنزيل Ollama <bdi className="ltr muted" style={{ fontSize: 12 }}>ollama.com</bdi>
        </button>
      </div>
    </div>
  );
}
