import { useQuery } from "@tanstack/react-query";
import { get, type EngineSettings } from "../api";
import { API_BASE } from "../config";
import { useHealth } from "../components/Layout";

export default function SettingsPage() {
  const health = useHealth();
  const settings = useQuery({ queryKey: ["settings"], queryFn: () => get<EngineSettings>("/settings") });
  const rows: [string, string | number | undefined][] = [
    ["نموذج الترجمة", settings.data?.model],
    ["نموذج قراءة الصور", settings.data?.vision_model],
    ["نافذة السياق (num_ctx)", settings.data?.num_ctx],
    ["ميزانية ذاكرة الرواية (رموز)", settings.data?.context_budget],
    ["نموذج التضمين للأمثلة (على المعالج)", settings.data?.embed_model],
    ["أدنى تشابه لمثال", settings.data?.example_threshold],
    ["عنوان Ollama", settings.data?.ollama_url],
    ["المحرّك", API_BASE],
    ["قاعدة البيانات", settings.data?.db_path],
  ];
  return (
    <div className="page">
      <h1>النماذج والإعدادات</h1>
      <p className="sub">كل شيء يعمل على هذا الجهاز؛ لا يُرسَل أي نص إلى الإنترنت.</p>
      <h2>حالة النموذج المحلي</h2>
      <div className="card aside-card">
        <span className={`dot ${health.data?.status === "ok" ? "" : "off"}`} />
        {health.data?.status === "ok" ? "Ollama يعمل والنموذج مثبّت." : health.data?.detail ?? "…"}
      </div>
      <h2>الإعدادات الفعلية</h2>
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
      <p className="muted" style={{ marginTop: 16 }}>
        لتغيير الإعدادات عدّل ملف <code className="ltr">settings.json</code> (يظهر مساره بالأمر{" "}
        <code className="ltr">uv run engine settings</code>) ثم أعد تشغيل المحرّك.
      </p>
    </div>
  );
}
