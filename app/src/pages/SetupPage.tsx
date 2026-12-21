import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import { get, patch, post, put, type DataInfo, type EngineSettings } from "../api";
import { RequiredModels, usePulls } from "../components/ModelManager";
import { OllamaMissing, useOllama } from "../components/Ollama";
import { inTauri, pickFolder } from "../lib/files";
import { LanguageSwitch, tr } from "../i18n";

const steps = () => [tr("البيانات", "Data"), "Ollama", tr("النماذج", "Models"), tr("المشروع", "Project"), tr("الفصل", "Chapter")];

function Buttons({ back, children }: { back?: () => void; children: React.ReactNode }) {
  return (
    <div className="toolbar wizard-buttons">
      {children}
      {back && <button className="btn" onClick={back}>{tr("السابق", "Back")}</button>}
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
      <h1>{tr("أهلًا بك في مترجم أدبي", "Welcome to Literary Translator")}</h1>
      <p>
        {tr(
          "يترجم الروايات الإنجليزية إلى عربية فصيحة أدبية على جهازك. رواياتك لا تغادره أبدًا.",
          "It translates English novels into literary Modern Standard Arabic on your computer. Your novels never leave it.",
        )}
      </p>
      <h3>{tr("أين تُحفظ رواياتك؟", "Where should your novels be kept?")}</h3>
      <div className="card folder-row">
        <bdi className="ltr">{folder ?? "…"}</bdi>
        {inTauri() && (
          <button className="btn small" onClick={async () => setChosen((await pickFolder()) ?? chosen)}>{tr("مجلد آخر…", "Another folder…")}</button>
        )}
      </div>
      <p className="muted">
        {tr(
          "المجلد المقترح مناسب لأغلب الناس، ويمكن تغييره لاحقًا من الإعدادات.",
          "The suggested folder suits most people, and you can change it later in Settings.",
        )}
      </p>
      {save.error && <div className="error-box">{save.error.message}</div>}
      <Buttons>
        <button className="btn primary" disabled={!folder || save.isPending} onClick={() => save.mutate()}>{tr("التالي", "Next")}</button>
      </Buttons>
    </>
  );
}

function OllamaStep({ next, back }: { next: () => void; back: () => void }) {
  const ollama = useOllama();
  return (
    <>
      <h1>{tr("برنامج Ollama", "Ollama")}</h1>
      {ollama.data?.running ? (
        <p className="ok-line">✓ Ollama <bdi className="ltr">{ollama.data.version}</bdi> {tr("يعمل على جهازك.", "is running on your computer.")}</p>
      ) : (
        <OllamaMissing status={ollama.data} checking={ollama.isFetching} onCheck={() => ollama.refetch()} />
      )}
      <Buttons back={back}>
        <button className="btn primary" disabled={!ollama.data?.running} onClick={next}>{tr("التالي", "Next")}</button>
      </Buttons>
    </>
  );
}

const sizes = () => [
  {
    model: "gemma3:12b",
    title: tr("الأفضل جودة", "Best quality"),
    size: "8.2 GB",
    hint: tr("يحتاج إلى نحو 10 غيغابايت من ذاكرة البطاقة أو الحاسوب.", "Needs about 10 GB of graphics or computer memory."),
  },
  { model: "gemma3:4b", title: tr("الأخف", "Lightest"), size: "3.4 GB", hint: tr("للأجهزة المحدودة؛ جودته أقل.", "For modest computers; lower quality.") },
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
      <h1>{tr("نماذج الترجمة", "Translation models")}</h1>
      <p>{tr("تُنزَّل مرة واحدة، ثم يعمل كل شيء دون إنترنت.", "They are downloaded once; then everything works offline.")}</p>
      <div className="choices">
        {sizes().map((s) => (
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
      {status && !status.running && <div className="error-box">{tr("توقّف Ollama. شغّله لمتابعة التنزيل.", "Ollama stopped. Start it to continue the download.")}</div>}
      {choose.error && <div className="error-box">{choose.error.message}</div>}
      {!ready && <p className="muted">
          {tr("يمكنك المتابعة أثناء التنزيل؛ لكن الترجمة تنتظر اكتماله.", "You can continue while it downloads; translation waits until it is done.")}
        </p>}
      <Buttons back={back}>
        <button className={`btn ${ready ? "primary" : ""}`} onClick={next}>{ready ? tr("التالي", "Next") : tr("متابعة أثناء التنزيل", "Continue while downloading")}</button>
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
      <h1>{tr("مشروعك الأول", "Your first project")}</h1>
      <p>
        {tr(
          "لكل رواية مشروع مستقل بذاكرته: أسماء الشخصيات والمصطلحات وأسلوبها.",
          "Each novel has its own project with its own memory: character names, terms and style.",
        )}
      </p>
      <div className="field">
        <label>{tr("عنوان الرواية بالعربية", "Title in Arabic")}</label>
        <input value={title} onChange={(e) => setTitle(e.target.value)} autoFocus />
      </div>
      <div className="field">
        <label>{tr("العنوان الأصلي (اختياري)", "Original title (optional)")}</label>
        <input className="ltr" value={original} onChange={(e) => setOriginal(e.target.value)} />
      </div>
      <div className="field">
        <label>{tr("المؤلف (اختياري)", "Author (optional)")}</label>
        <input className="ltr" value={author} onChange={(e) => setAuthor(e.target.value)} />
      </div>
      {create.error && <div className="error-box">{create.error.message}</div>}
      <Buttons back={back}>
        <button className="btn primary" disabled={!title.trim() || create.isPending} onClick={() => create.mutate()}>{tr("إنشاء", "Create")}</button>
      </Buttons>
    </>
  );
}

/** First-run wizard: data folder, Ollama, models, first project, first chapter. */
export default function SetupPage() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  // kept for the session, so switching the interface language doesn't restart the wizard
  const [step, setStepState] = useState(() => Number(sessionStorage.getItem("lt.setup.step") ?? 0));
  const [projectId, setProjectIdState] = useState<number | undefined>(
    () => Number(sessionStorage.getItem("lt.setup.project")) || undefined,
  );
  const setStep = (update: (s: number) => number) =>
    setStepState((s) => {
      const value = update(s);
      sessionStorage.setItem("lt.setup.step", String(value));
      return value;
    });
  const setProjectId = (id: number) => {
    sessionStorage.setItem("lt.setup.project", String(id));
    setProjectIdState(id);
  };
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
      <div className="wizard-lang">
        <LanguageSwitch />
      </div>
      <ol className="wizard-steps">
        {steps().map((label, i) => (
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
            <h1>{tr("الفصل الأول", "The first chapter")}</h1>
            <p>
              {tr(
                "أضف فصلًا إنجليزيًا: ملف TXT أو DOCX، أو صور صفحاته، أو الصق نصّه. ثم اضغط «إضافة وبدء الترجمة».",
                "Add an English chapter: a TXT or DOCX file, images of its pages, or paste its text. Then click “Add and start translating”.",
              )}
            </p>
            <Buttons>
              <button className="btn primary" onClick={() => navigate(`/projects/${projectId}/chapters/new?tab=files`)}>
                {tr("اختيار ملف", "Choose a file")}
              </button>
              <button className="btn" onClick={() => navigate(`/projects/${projectId}/chapters/new`)}>
                {tr("لصق النص", "Paste the text")}
              </button>
              <button className="btn" onClick={() => navigate(`/projects/${projectId}`)}>
                {tr("لاحقًا", "Later")}
              </button>
            </Buttons>
          </>
        )}
      </div>
      {step < 4 && (
        <button className="linklike inline muted" onClick={() => skip.mutate()} disabled={skip.isPending}>
          {tr("تخطّي الإعداد", "Skip setup")}
        </button>
      )}
    </div>
  );
}
