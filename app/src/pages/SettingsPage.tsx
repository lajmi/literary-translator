import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router";
import { get, type About, type EngineSettings } from "../api";
import AppUpdate from "../components/AppUpdate";
import { AddModel, DefaultModels, InstalledModels, LoadedModels, RequiredModels, usePulls } from "../components/ModelManager";
import { OllamaMissing, useOllama } from "../components/Ollama";
import { apiBase, openLogsFolder } from "../config";
import { inTauri } from "../lib/files";
import DataSection from "./settings/DataSection";

const TABS = [
  ["models", "النماذج"],
  ["data", "البيانات والنسخ الاحتياطي"],
  ["about", "حول التطبيق"],
] as const;
type Tab = (typeof TABS)[number][0];

function ModelsSection() {
  const ollama = useOllama(4_000);
  const pulls = usePulls();
  const status = ollama.data;
  if (!status) return <p className="muted">…</p>;
  if (!status.running)
    return (
      <div className="card aside-card">
        <OllamaMissing status={status} checking={ollama.isFetching} onCheck={() => ollama.refetch()} />
      </div>
    );
  return (
    <>
      <p className="sub">
        Ollama <bdi className="ltr">{status.version}</bdi> يعمل على جهازك.
      </p>
      <h2>النماذج المطلوبة</h2>
      <RequiredModels status={status} pulls={pulls} />
      <h2>النماذج الافتراضية</h2>
      <DefaultModels status={status} />
      <h2>في الذاكرة الآن</h2>
      <LoadedModels status={status} />
      <h2>كل النماذج المثبّتة</h2>
      <InstalledModels status={status} />
      <AddModel pulls={pulls} status={status} />
    </>
  );
}

function AboutSection() {
  const about = useQuery({ queryKey: ["about"], queryFn: () => get<About>("/about") });
  const settings = useQuery({ queryKey: ["settings"], queryFn: () => get<EngineSettings>("/settings") });
  const [error, setError] = useState<string | null>(null);
  const rows: [string, string | number | undefined][] = [
    ["الإصدار", about.data?.version],
    ["مجلد البيانات", about.data?.data_folder],
    ["مجلد السجلات", about.data?.log_dir],
    ["ملف الإعدادات", about.data?.settings_path],
    ["نافذة السياق (num_ctx)", settings.data?.num_ctx],
    ["ميزانية ذاكرة الرواية (رموز)", settings.data?.context_budget],
    ["أدنى تشابه لمثال", settings.data?.example_threshold],
    ["عنوان Ollama", settings.data?.ollama_url],
    ["المحرّك", apiBase()],
  ];
  return (
    <>
      <p className="sub">مترجم أدبي: ترجمة الروايات إلى العربية على جهازك. لا يُرسَل أي نص إلى الإنترنت.</p>
      <div className="card" style={{ overflow: "hidden" }}>
        <table className="data">
          <tbody>
            {rows.map(([k, v]) => (
              <tr key={k}>
                <td style={{ width: 260 }} className="muted">{k}</td>
                <td className="ltr" style={{ textAlign: "right" }}>{v ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="toolbar" style={{ marginTop: 16 }}>
        <button
          className="btn"
          disabled={!inTauri()}
          onClick={() => openLogsFolder().catch((e) => setError(String(e)))}
        >
          فتح مجلد السجلات
        </button>
      </div>
      {error && <div className="error-box">{error}</div>}
      <AppUpdate current={about.data?.version} />
    </>
  );
}

export default function SettingsPage() {
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as Tab) || "models";
  return (
    <div className="page settings">
      <h1>النماذج والإعدادات</h1>
      <div className="segmented" style={{ marginTop: 14 }}>
        {TABS.map(([id, label]) => (
          <button key={id} className={tab === id ? "on" : ""} onClick={() => setParams({ tab: id }, { replace: true })}>
            {label}
          </button>
        ))}
      </div>
      {tab === "models" && <ModelsSection />}
      {tab === "data" && <DataSection />}
      {tab === "about" && <AboutSection />}
    </div>
  );
}
