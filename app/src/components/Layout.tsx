import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Navigate, NavLink, Outlet, useLocation } from "react-router";
import { get, type Health, type SetupInfo } from "../api";
import { apiBase } from "../config";
import { BookIcon, ColumnsIcon, GearIcon, UsersIcon } from "./Icons";
import { useTranslationWatcher } from "../lib/translations";
import { OllamaMissing, useOllama } from "./Ollama";
import { LanguageSwitch, tr } from "../i18n";

const nav = () => [
  { to: "/", label: tr("المشاريع", "Projects"), icon: <BookIcon />, end: true },
  { to: "/editor", label: tr("المحرر", "Editor"), icon: <ColumnsIcon /> },
  { to: "/memory", label: tr("ذاكرة الرواية", "Novel memory"), icon: <UsersIcon /> },
  { to: "/settings", label: tr("النماذج والإعدادات", "Models & settings"), icon: <GearIcon /> },
];

/** Local model status, polled from GET /health. */
export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: async (): Promise<Health> => {
      try {
        return (await (await fetch(`${apiBase()}/health`)).json()) as Health;
      } catch (err) {
        // 503 still carries a body; a network error means the engine itself is down
        return { status: "error", ollama: false, model: "", model_available: false, detail: String(err) };
      }
    },
    refetchInterval: 15_000,
  });
}

function ModelCard() {
  const { data } = useHealth();
  const ok = data?.status === "ok";
  const state = !data
    ? "…"
    : ok
      ? tr("يعمل على الجهاز · دون إنترنت", "Running on this computer · offline")
      : data.model
        ? data.ollama
          ? tr("النموذج غير مثبّت", "Model not installed")
          : tr("Ollama متوقف", "Ollama stopped")
        : tr("المحرّك غير متاح", "Engine unavailable");
  return (
    <div className="model-card">
      <div className="label">{tr("النموذج المحلي", "Local model")}</div>
      <div className="name">{data?.model || "—"}</div>
      <div>
        <span className={`dot ${ok ? "" : "off"}`} />
        {state}
      </div>
    </div>
  );
}

/** Shown on start when Ollama isn't there; editing and exporting work without it. */
function OllamaGate({ children }: { children: React.ReactNode }) {
  const ollama = useOllama();
  const [dismissed, setDismissed] = useState(false);
  const { pathname } = useLocation();
  if (ollama.data?.running && !dismissed) setDismissed(true); // seen running: never interrupt later
  if (!ollama.data || ollama.data.running || dismissed || pathname === "/settings") return children;
  return (
    <div className="page">
      <div className="card fullscreen-card">
        <h1>Ollama {ollama.data.binary ? tr("لا يعمل", "is not running") : tr("غير مثبّت", "is not installed")}</h1>
        <OllamaMissing status={ollama.data} checking={ollama.isFetching} onCheck={() => ollama.refetch()} />
        <button className="linklike inline muted" style={{ marginTop: 18 }} onClick={() => setDismissed(true)}>
          {tr("متابعة دون ترجمة (للمراجعة والتصدير)", "Continue without translating (review and export)")}
        </button>
      </div>
    </div>
  );
}

export default function Layout() {
  const { pathname } = useLocation();
  const rail = pathname.startsWith("/editor"); // the editor needs the width
  const { data } = useHealth();
  useTranslationWatcher();
  const setup = useQuery({ queryKey: ["setup"], queryFn: () => get<SetupInfo>("/setup"), staleTime: Infinity });
  if (setup.data?.needed) return <Navigate to="/setup" replace />;
  if (setup.isLoading) return null;
  return (
    <div className="app">
      <aside className={`sidebar ${rail ? "rail" : ""}`}>
        <div className="brand">
          <div className="brand-mark">{tr("م", "L")}</div>
          {!rail && (
            <div>
              <div className="brand-name">{tr("مترجم أدبي", "Literary Translator")}</div>
              <div className="brand-sub">{tr("ترجمة أدبية على جهازك", "Literary translation on your computer")}</div>
            </div>
          )}
        </div>
        <nav className="nav">
          {nav().map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              title={n.label}
              // project pages (/projects/:id) belong to "Projects"
              className={({ isActive }) =>
                isActive || (n.to === "/" && pathname.startsWith("/projects")) ? "active" : ""
              }
            >
              {n.icon}
              {!rail && n.label}
            </NavLink>
          ))}
        </nav>
        {rail ? (
          <span
            className={`dot rail-dot ${data?.status === "ok" ? "" : "off"}`}
            title={data?.model ?? ""}
          />
        ) : (
          <ModelCard />
        )}
        <LanguageSwitch compact={rail} />
      </aside>
      <main className="main">
        <OllamaGate>
          <Outlet />
        </OllamaGate>
      </main>
    </div>
  );
}
