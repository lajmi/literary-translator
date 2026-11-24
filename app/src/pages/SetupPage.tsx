import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import { get, patch, post, put, type DataInfo, type EngineSettings } from "../api";
import { RequiredModels, usePulls } from "../components/ModelManager";
import { OllamaMissing, useOllama } from "../components/Ollama";
import { inTauri, pickFolder } from "../lib/files";

const STEPS = ["البيانات", "Ollama", "النماذج", "المشروع", "الفصل"];

function Buttons({ back, children }: { back?: () => void; children: React.ReactNode }) {
  return (
    <div className="toolbar wizard-buttons">
      {children}
      {back && <button className="btn" onClick={back}>السابق</button>}
    </div>
  );
}

function FolderStep({ next }: { next: () => void }) {
  const qc = useQueryClient();
  const data = useQuery({ queryKey: ["data"], queryFn: () => get<DataInfo>("/data") });
  const [chosen, setChosen] = useState<string | null>(null);
  const folder = chosen ?? data.data?.folder;
  const save = useMutation({
    mutationFn: async () => {
      if (chosen && chosen !== data.data?.folder) await put("/data/folder", { path: chosen });
      await post("/setup/seed"); // global style rules and phrasebook, in the chosen library
    },
    onSuccess: () => {
      qc.invalidateQueries();
      next();
    },
  });
  return (
    <>
      <h1>أهلًا بك في مترجم أدبي</h1>
      <p>يترجم الروايات الإنجليزية إلى عربية فصيحة أدبية على جهازك. رواياتك لا تغادره أبدًا.</p>
      <h3>أين تُحفظ رواياتك؟</h3>
      <div className="card folder-row">
        <bdi className="ltr">{folder ?? "…"}</bdi>
        {inTauri() && (
          <button className="btn small" onClick={async () => setChosen((await pickFolder()) ?? chosen)}>مجلد آخر…</button>
        )}
      </div>
      <p className="muted">المجلد المقترح مناسب لأغلب الناس، ويمكن تغييره لاحقًا من الإعدادات.</p>
      {save.error && <div className="error-box">{save.error.message}</div>}
      <Buttons>
        <button className="btn primary" disabled={!folder || save.isPending} onClick={() => save.mutate()}>التالي</button>
      </Buttons>
    </>
  );
}

function OllamaStep({ next, back }: { next: () => void; back: () => void }) {
  const ollama = useOllama();
  return (
    <>
      <h1>برنامج Ollama</h1>
      {ollama.data?.running ? (
        <p className="ok-line">✓ Ollama <bdi className="ltr">{ollama.data.version}</bdi> يعمل على جهازك.</p>
      ) : (
        <OllamaMissing status={ollama.data} checking={ollama.isFetching} onCheck={() => ollama.refetch()} />
      )}
      <Buttons back={back}>
        <button className="btn primary" disabled={!ollama.data?.running} onClick={next}>التالي</button>
      </Buttons>
    </>
  );
}

const SIZES = [
  { model: "gemma3:12b", title: "الأفضل جودة", size: "8.2 GB", hint: "يحتاج إلى نحو 10 غيغابايت من ذاكرة البطاقة أو الحاسوب." },
  { model: "gemma3:4b", title: "الأخف", size: "3.4 GB", hint: "للأجهزة المحدودة؛ جودته أقل." },
];

function ModelsStep({ next, back }: { next: () => void; back: () => void }) {
  const qc = useQueryClient();
  const ollama = useOllama(5_000);
  const pulls = usePulls();
  const settings = useQuery({ queryKey: ["settings"], queryFn: () => get<EngineSettings>("/settings") });
  const choose = useMutation({
    mutationFn: (model: string) => patch("/settings", { model, vision_model: model }),
    onSuccess: () => ["settings", "ollama", "health"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
  const status = ollama.data;
  const ready = status?.running && status.required.every((r) => r.installed);
  return (
    <>
      <h1>نماذج الترجمة</h1>
      <p>تُنزَّل مرة واحدة، ثم يعمل كل شيء دون إنترنت.</p>
      <div className="choices">
        {SIZES.map((s) => (
          <button
            key={s.model}
            className={`card choice ${settings.data?.model === s.model ? "on" : ""}`}
            disabled={choose.isPending}
            onClick={() => choose.mutate(s.model)}
          >
            <strong>{s.title}</strong>
            <span><bdi className="ltr">{s.model} · {s.size}</bdi></span>
            <span className="muted">{s.hint}</span>
          </button>
        ))}
      </div>
      {status?.running && <RequiredModels status={status} pulls={pulls} />}
      {status && !status.running && <div className="error-box">توقّف Ollama. شغّله لمتابعة التنزيل.</div>}
      {choose.error && <div className="error-box">{choose.error.message}</div>}
      {!ready && <p className="muted">يمكنك المتابعة أثناء التنزيل؛ لكن الترجمة تنتظر اكتماله.</p>}
      <Buttons back={back}>
        <button className={`btn ${ready ? "primary" : ""}`} onClick={next}>{ready ? "التالي" : "متابعة أثناء التنزيل"}</button>
      </Buttons>
    </>
  );
}

function ProjectStep({ next, back }: { next: (projectId: number) => void; back: () => void }) {
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const [original, setOriginal] = useState("");
  const [author, setAuthor] = useState("");
  const create = useMutation({
    mutationFn: async () => {
      const p = await post<{ id: number }>("/projects", { title: title.trim(), original_title: original, author });
      await post("/setup/complete");
      return p.id;
    },
    onSuccess: (id) => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.setQueryData(["setup"], { needed: false, done: true, projects: 1 }); // Layout must not send us back
      next(id);
    },
  });
  return (
    <>
      <h1>مشروعك الأول</h1>
      <p>لكل رواية مشروع مستقل بذاكرته: أسماء الشخصيات والمصطلحات وأسلوبها.</p>
      <div className="field">
        <label>عنوان الرواية بالعربية</label>
        <input value={title} onChange={(e) => setTitle(e.target.value)} autoFocus />
      </div>
      <div className="field">
        <label>العنوان الأصلي (اختياري)</label>
        <input className="ltr" value={original} onChange={(e) => setOriginal(e.target.value)} />
      </div>
      <div className="field">
        <label>المؤلف (اختياري)</label>
        <input className="ltr" value={author} onChange={(e) => setAuthor(e.target.value)} />
      </div>
      {create.error && <div className="error-box">{create.error.message}</div>}
      <Buttons back={back}>
        <button className="btn primary" disabled={!title.trim() || create.isPending} onClick={() => create.mutate()}>إنشاء</button>
      </Buttons>
    </>
  );
}

/** First-run wizard: data folder, Ollama, models, first project, first chapter. */
export default function SetupPage() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [step, setStep] = useState(0);
  const [projectId, setProjectId] = useState<number>();
  const skip = useMutation({
    mutationFn: () => post("/setup/complete"),
    onSuccess: () => {
      qc.setQueryData(["setup"], { needed: false, done: true, projects: 0 });
      navigate("/");
    },
  });
  const back = () => setStep((s) => s - 1);
  const next = () => setStep((s) => s + 1);
  return (
    <div className="wizard">
      <ol className="wizard-steps">
        {STEPS.map((label, i) => (
          <li key={label} className={i === step ? "on" : i < step ? "past" : ""} aria-current={i === step ? "step" : undefined}>
            <span>{i < step ? "✓" : i + 1}</span> {label}
          </li>
        ))}
      </ol>
      <div className="card wizard-card">
        {step === 0 && <FolderStep next={next} />}
        {step === 1 && <OllamaStep next={next} back={back} />}
        {step === 2 && <ModelsStep next={next} back={back} />}
        {step === 3 && <ProjectStep back={back} next={(id) => { setProjectId(id); next(); }} />}
        {step === 4 && (
          <>
            <h1>الفصل الأول</h1>
            <p>أضف فصلًا إنجليزيًا: ملف TXT أو DOCX، أو صور صفحاته، أو الصق نصّه. ثم اضغط «إضافة وبدء الترجمة».</p>
            <Buttons>
              <button className="btn primary" onClick={() => navigate(`/projects/${projectId}/chapters/new?tab=files`)}>اختيار ملف</button>
              <button className="btn" onClick={() => navigate(`/projects/${projectId}/chapters/new`)}>لصق النص</button>
              <button className="btn" onClick={() => navigate(`/projects/${projectId}`)}>لاحقًا</button>
            </Buttons>
          </>
        )}
      </div>
      {step < 4 && (
        <button className="linklike inline muted" onClick={() => skip.mutate()} disabled={skip.isPending}>
          تخطّي الإعداد
        </button>
      )}
    </div>
  );
}
