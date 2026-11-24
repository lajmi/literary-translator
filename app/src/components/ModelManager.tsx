import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { del, get, patch, post, type EngineSettings, type InstalledModel, type OllamaStatus, type Pull, type Role } from "../api";
import { bytes } from "../lib/format";

export const ROLE: Record<Role, string> = {
  translation: "الترجمة",
  vision: "قراءة الصور",
  embedding: "الأمثلة",
};

const ACTIVE = new Set<Pull["state"]>(["downloading", "finishing"]);
const sameModel = (a: string, b: string) => {
  const full = (n: string) => (n.includes(":") ? n : `${n}:latest`);
  return full(a) === full(b);
};

/** Downloads running in the engine; when one ends, the model lists are refreshed. */
export function usePulls() {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["pulls"],
    queryFn: () => get<Pull[]>("/ollama/pulls"),
    refetchInterval: (q) => (q.state.data?.some((p) => ACTIVE.has(p.state)) ? 700 : false),
  });
  const active = (query.data ?? []).filter((p) => ACTIVE.has(p.state)).length;
  const before = useRef(0);
  useEffect(() => {
    if (active < before.current) {
      qc.invalidateQueries({ queryKey: ["ollama"] });
      qc.invalidateQueries({ queryKey: ["health"] });
    }
    before.current = active;
  }, [active, qc]);
  const start = useMutation({
    mutationFn: (model: string) => post<Pull>("/ollama/pulls", { model }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["pulls"] }),
  });
  const cancel = useMutation({
    mutationFn: (model: string) => del(`/ollama/pulls?model=${encodeURIComponent(model)}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["pulls"] }),
  });
  return { pulls: query.data ?? [], start, cancel };
}

type Pulls = ReturnType<typeof usePulls>;

function PullBar({ pull, onCancel, onRetry }: { pull: Pull; onCancel: () => void; onRetry: () => void }) {
  if (pull.state === "failed" || pull.state === "cancelled")
    return (
      <div className="pull">
        <span className="pull-text" style={{ color: pull.error ? "var(--red)" : undefined }}>
          {pull.error ? `تعذّر التنزيل: ${pull.error}` : "أُوقف التنزيل؛ يُستأنف من حيث توقف."}
        </span>
        <button className="btn small" onClick={onRetry}>متابعة التنزيل</button>
      </div>
    );
  if (!ACTIVE.has(pull.state)) return null;
  return (
    <div className="pull">
      <div className="bar" role="progressbar" aria-valuenow={pull.percent} aria-valuemin={0} aria-valuemax={100}>
        <div style={{ width: `${pull.percent}%` }} />
      </div>
      <span className="pull-text">
        {pull.state === "finishing" ? "يتحقّق من الملف…" : pull.total ? (
          <bdi className="ltr">{pull.percent.toFixed(0)}% · {bytes(pull.completed)} / {bytes(pull.total)}</bdi>
        ) : "يبدأ التنزيل…"}
      </span>
      <button className="btn small" onClick={onCancel}>إيقاف</button>
    </div>
  );
}

/** The models the app needs, with their downloads. */
export function RequiredModels({ status, pulls }: { status: OllamaStatus; pulls: Pulls }) {
  const missing = status.required.filter((r) => !r.installed);
  const idle = missing.filter((r) => !pulls.pulls.some((p) => p.model === r.model && ACTIVE.has(p.state)));
  return (
    <div className="card model-list">
      {status.required.map((r) => {
        const pull = pulls.pulls.find((p) => p.model === r.model);
        return (
          <div className="model-row" key={r.model}>
            <div className="model-main">
              <div>
                <bdi className="ltr model-name">{r.model}</bdi>{" "}
                {r.roles.map((role) => (
                  <span className="pill" key={role}>{ROLE[role]}</span>
                ))}
              </div>
              <span className="muted" style={{ fontSize: 12.5 }}>{r.size ? <bdi className="ltr">{bytes(r.size)}</bdi> : null}</span>
            </div>
            {r.installed ? (
              <span className="pill green">مثبّت</span>
            ) : pull && pull.state !== "done" ? (
              <PullBar pull={pull} onCancel={() => pulls.cancel.mutate(r.model)} onRetry={() => pulls.start.mutate(r.model)} />
            ) : (
              <button className="btn small primary" onClick={() => pulls.start.mutate(r.model)}>تنزيل</button>
            )}
          </div>
        );
      })}
      {idle.length > 1 && (
        <div className="model-row">
          <button className="btn primary" onClick={() => idle.forEach((r) => pulls.start.mutate(r.model))}>
            تنزيل كل الناقص{idle.every((r) => r.size) ? <> (<bdi className="ltr">{bytes(idle.reduce((n, r) => n + (r.size ?? 0), 0))}</bdi>)</> : null}
          </button>
        </div>
      )}
      {pulls.start.error && <div className="error-box">{pulls.start.error.message}</div>}
    </div>
  );
}

/** What is in memory now, and whether it fits on the graphics card. */
export function LoadedModels({ status }: { status: OllamaStatus }) {
  if (!status.loaded.length) return <p className="muted">لا نموذج محمّل الآن؛ يُحمَّل عند أول ترجمة.</p>;
  return (
    <div className="card model-list">
      {status.loaded.map((m) => {
        // the embedding model runs on the processor on purpose
        const onPurpose = status.required.some((r) => sameModel(r.model, m.name) && r.roles.every((x) => x === "embedding"));
        return (
          <div className="model-row loaded" key={m.name}>
            <div className="model-main">
              <span><bdi className="ltr model-name">{m.name}</bdi></span>
              <span className="muted" style={{ fontSize: 12.5 }}><bdi className="ltr">{bytes(m.size)}</bdi></span>
            </div>
            <div className="split" title={`GPU ${m.gpu_percent}% · CPU ${m.cpu_percent}%`}>
              <div className="split-gpu" style={{ width: `${m.gpu_percent}%` }} />
            </div>
            <span className="pull-text">بطاقة الرسوم {m.gpu_percent}% · المعالج {m.cpu_percent}%</span>
            {onPurpose ? (
              <p className="hint">يعمل على المعالج عمدًا، كي تبقى بطاقة الرسوم لنموذج الترجمة.</p>
            ) : (
              !m.fits && (
                <p className="hint warn">
                  {m.gpu_percent === 0
                    ? "يعمل النموذج كله على المعالج، فالترجمة أبطأ بكثير."
                    : "لا يتّسع النموذج كله في ذاكرة بطاقة الرسوم، فالترجمة أبطأ."}{" "}
                  لتسريعها: أغلق البرامج التي تستعمل البطاقة، أو اختر نموذجًا أصغر مثل{" "}
                  <bdi className="ltr">gemma3:4b</bdi> (جودة أقل).
                </p>
              )
            )}
          </div>
        );
      })}
    </div>
  );
}

const PICKS: { key: "model" | "vision_model" | "embed_model"; role: Role; label: string; capability: string }[] = [
  { key: "model", role: "translation", label: "نموذج الترجمة", capability: "completion" },
  { key: "vision_model", role: "vision", label: "نموذج قراءة الصور", capability: "vision" },
  { key: "embed_model", role: "embedding", label: "نموذج الأمثلة (التضمين)", capability: "embedding" },
];

/** Choose the default model of each role among the installed, local ones. */
export function DefaultModels({ status }: { status: OllamaStatus }) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"], queryFn: () => get<EngineSettings>("/settings") });
  const save = useMutation({
    mutationFn: (change: Partial<EngineSettings>) => patch("/settings", change),
    onSuccess: () => ["settings", "ollama", "health"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
  if (!settings.data) return null;
  const usable = (m: InstalledModel, capability: string) =>
    !m.remote && (m.capabilities === null || m.capabilities.includes(capability));
  return (
    <div className="card model-list">
      {PICKS.map((p) => {
        const current = settings.data[p.key];
        const names = status.installed.filter((m) => usable(m, p.capability)).map((m) => m.name);
        const listed = names.find((n) => sameModel(n, current));
        return (
          <div className="model-row" key={p.key}>
            <div className="model-main">{p.label}</div>
            <select
              className="ltr"
              value={listed ?? current}
              disabled={save.isPending}
              onChange={(e) => save.mutate({ [p.key]: e.target.value })}
            >
              {!listed && <option value={current}>{current} (غير مثبّت)</option>}
              {names.map((n) => (
                <option key={n} value={n}>{n}</option>
              ))}
            </select>
          </div>
        );
      })}
      {save.error && <div className="error-box">{save.error.message}</div>}
    </div>
  );
}

/** Every installed model, with deletion (confirmed inline). */
export function InstalledModels({ status }: { status: OllamaStatus }) {
  const qc = useQueryClient();
  const [confirming, setConfirming] = useState<string | null>(null);
  const remove = useMutation({
    mutationFn: (model: string) => del(`/ollama/models?model=${encodeURIComponent(model)}`),
    onSettled: () => {
      setConfirming(null);
      ["ollama", "health"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
    },
  });
  if (!status.installed.length) return <p className="muted">لا نماذج مثبّتة بعد.</p>;
  return (
    <div className="card model-list">
      {status.installed.map((m) => (
        <div className="model-row" key={m.name}>
          <div className="model-main">
            <div>
              <bdi className="ltr model-name">{m.name}</bdi>{" "}
              {m.roles.map((r) => <span className="pill green" key={r}>{ROLE[r]}</span>)}
              {m.remote && <span className="pill red">خادم بعيد: غير مسموح</span>}
            </div>
            <span className="muted" style={{ fontSize: 12.5 }}>
              <bdi className="ltr">{[bytes(m.size), m.parameter_size, m.quantization].filter(Boolean).join(" · ")}</bdi>
            </span>
          </div>
          {confirming === m.name ? (
            <span className="confirm-inline">
              {m.roles.length ? "التطبيق يستعمله. حذفه؟" : "حذف النموذج؟"}
              <button className="btn small danger" disabled={remove.isPending} onClick={() => remove.mutate(m.name)}>حذف</button>
              <button className="btn small" onClick={() => setConfirming(null)}>إلغاء</button>
            </span>
          ) : (
            <button className="btn small" onClick={() => setConfirming(m.name)}>حذف</button>
          )}
        </div>
      ))}
      {remove.error && <div className="error-box">{remove.error.message}</div>}
    </div>
  );
}

/** Download any other model by its Ollama name. */
export function AddModel({ pulls, status }: { pulls: Pulls; status: OllamaStatus }) {
  const [name, setName] = useState("");
  const others = pulls.pulls.filter((p) => p.state !== "done" && !status.required.some((r) => r.model === p.model));
  return (
    <>
      <form
        className="toolbar"
        onSubmit={(e) => {
          e.preventDefault();
          pulls.start.mutate(name.trim(), { onSuccess: () => setName("") });
        }}
      >
        <input className="text-input ltr" value={name} placeholder="gemma3:4b" onChange={(e) => setName(e.target.value)} />
        <button className="btn" disabled={!name.trim() || pulls.start.isPending}>تنزيل نموذج آخر</button>
      </form>
      {others.map((p) => (
        <div className="card model-list" key={p.model}>
          <div className="model-row">
            <bdi className="ltr model-name">{p.model}</bdi>
            <PullBar pull={p} onCancel={() => pulls.cancel.mutate(p.model)} onRetry={() => pulls.start.mutate(p.model)} />
          </div>
        </div>
      ))}
    </>
  );
}
