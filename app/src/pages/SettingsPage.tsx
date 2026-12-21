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
import { LanguageSwitch, tr } from "../i18n";

type Tab = "models" | "data" | "about";
const tabs = (): [Tab, string][] => [
  ["models", tr("النماذج", "Models")],
  ["data", tr("البيانات والنسخ الاحتياطي", "Data and backups")],
  ["about", tr("حول التطبيق", "About")],
];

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
        Ollama <bdi className="ltr">{status.version}</bdi> {tr("يعمل على جهازك.", "is running on your computer.")}
      </p>
      <h2>{tr("النماذج المطلوبة", "Required models")}</h2>
      <RequiredModels status={status} pulls={pulls} />
      <h2>{tr("النماذج الافتراضية", "Default models")}</h2>
      <DefaultModels status={status} />
      <h2>{tr("في الذاكرة الآن", "Loaded now")}</h2>
      <LoadedModels status={status} />
      <h2>{tr("كل النماذج المثبّتة", "All installed models")}</h2>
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
    [tr("الإصدار", "Version"), about.data?.version],
    [tr("مجلد البيانات", "Data folder"), about.data?.data_folder],
    [tr("مجلد السجلات", "Logs folder"), about.data?.log_dir],
    [tr("ملف الإعدادات", "Settings file"), about.data?.settings_path],
    [tr("نافذة السياق (num_ctx)", "Context window (num_ctx)"), settings.data?.num_ctx],
    [tr("ميزانية ذاكرة الرواية (رموز)", "Novel memory budget (tokens)"), settings.data?.context_budget],
    [tr("أدنى تشابه لمثال", "Minimum example similarity"), settings.data?.example_threshold],
    [tr("عنوان Ollama", "Ollama address"), settings.data?.ollama_url],
    [tr("المحرّك", "Engine"), apiBase()],
  ];
  return (
    <>
      <p className="sub">
        {tr(
          "مترجم أدبي: ترجمة الروايات إلى العربية على جهازك. لا يُرسَل أي نص إلى الإنترنت.",
          "Literary Translator: translates novels into Arabic on your computer. No text is ever sent to the internet.",
        )}
      </p>
      <h2>{tr("لغة الواجهة", "Interface language")}</h2>
      <p className="muted">
        {tr(
          "تتغيّر لغة القوائم والأزرار فقط؛ الترجمة تبقى بالعربية.",
          "Only menus and buttons change; translations stay in Arabic.",
        )}
      </p>
      <LanguageSwitch />
      <h2>{tr("معلومات", "Details")}</h2>
      <div className="card" style={{ overflow: "hidden" }}>
        <table className="data">
          <tbody>
            {rows.map(([k, v]) => (
              <tr key={k}>
                <td style={{ width: 260 }} className="muted">{k}</td>
                <td className="ltr ui-start">{v ?? "—"}</td>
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
          {tr("فتح مجلد السجلات", "Open logs folder")}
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
      <h1>{tr("النماذج والإعدادات", "Models & settings")}</h1>
      <div className="segmented" style={{ marginTop: 14 }}>
        {tabs().map(([id, label]) => (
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
