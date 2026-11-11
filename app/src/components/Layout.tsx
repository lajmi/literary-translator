import { useQuery } from "@tanstack/react-query";
import { NavLink, Outlet, useLocation } from "react-router";
import { get, type Health } from "../api";
import { BookIcon, ColumnsIcon, GearIcon, UsersIcon } from "./Icons";

const NAV = [
  { to: "/", label: "المشاريع", icon: <BookIcon />, end: true },
  { to: "/editor", label: "المحرر", icon: <ColumnsIcon /> },
  { to: "/memory", label: "ذاكرة الرواية", icon: <UsersIcon /> },
  { to: "/settings", label: "النماذج والإعدادات", icon: <GearIcon /> },
];

/** Local model status, polled from GET /health. */
export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: async (): Promise<Health> => {
      try {
        return await get<Health>("/health");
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
      ? "يعمل على الجهاز · دون إنترنت"
      : data.model
        ? data.ollama
          ? "النموذج غير مثبّت"
          : "Ollama متوقف"
        : "المحرّك غير متاح";
  return (
    <div className="model-card">
      <div className="label">النموذج المحلي</div>
      <div className="name">{data?.model || "—"}</div>
      <div>
        <span className={`dot ${ok ? "" : "off"}`} />
        {state}
      </div>
    </div>
  );
}

export default function Layout() {
  const { pathname } = useLocation();
  const rail = pathname.startsWith("/editor"); // the editor needs the width
  const { data } = useHealth();
  return (
    <div className="app">
      <aside className={`sidebar ${rail ? "rail" : ""}`}>
        <div className="brand">
          <div className="brand-mark">م</div>
          {!rail && (
            <div>
              <div className="brand-name">مترجم أدبي</div>
              <div className="brand-sub">ترجمة أدبية على جهازك</div>
            </div>
          )}
        </div>
        <nav className="nav">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              title={n.label}
              // project pages (/projects/:id) belong to "المشاريع"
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
      </aside>
      <main className="main">
        <Outlet />
      </main>
    </div>
  );
}
