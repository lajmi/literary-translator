import { useState } from "react";
import type { MemoryKind } from "../../api";
import Modal from "../../components/Modal";

type FieldType = "text" | "ltr" | "textarea" | "select" | "checkbox" | "number";
interface Field {
  name: string;
  label: string;
  type: FieldType;
  options?: [string, string][];
  required?: boolean;
  hint?: string;
}

const GENDERS: [string, string][] = [["male", "ذكر"], ["female", "أنثى"], ["unknown", "غير محدّد"]];
const CATEGORIES: [string, string][] = [
  ["place", "مكان"], ["term", "مصطلح"], ["title", "لقب"], ["item", "غرض"], ["other", "أخرى"],
];

export const FIELDS: Record<MemoryKind, Field[]> = {
  characters: [
    { name: "name_en", label: "الاسم الأصلي", type: "ltr", required: true },
    { name: "name_ar", label: "الترجمة المعتمدة", type: "text", required: true },
    { name: "gender", label: "الجنس", type: "select", options: GENDERS },
    { name: "aliases", label: "أسماء وألقاب أخرى", type: "textarea", hint: "سطر لكل اسم: the old policeman=الشرطي العجوز" },
    { name: "description", label: "الصلة", type: "text" },
    { name: "notes", label: "ملاحظات", type: "text" },
  ],
  glossary: [
    { name: "term_en", label: "المصطلح الأصلي", type: "ltr", required: true },
    { name: "term_ar", label: "الترجمة المعتمدة", type: "text", required: true },
    { name: "category", label: "النوع", type: "select", options: CATEGORIES },
    { name: "aliases", label: "صيغ عربية أخرى مقبولة", type: "text", hint: "مفصولة بـ | مثل: كوابيس" },
    { name: "case_sensitive", label: "حسّاس لحالة الأحرف", type: "checkbox" },
    { name: "notes", label: "ملاحظات", type: "text" },
  ],
  phrasebook: [
    { name: "phrase_en", label: "التعبير الأصلي", type: "ltr", required: true },
    { name: "variants", label: "الصيغ المصرّفة", type: "ltr", hint: "shrug | shrugs | shrugging" },
    { name: "phrase_ar", label: "الترجمة المفضّلة", type: "text", required: true },
    { name: "notes", label: "ملاحظات", type: "ltr", hint: "adapt gender to subject" },
  ],
  style: [
    { name: "rule_ar", label: "القاعدة", type: "textarea", required: true },
    { name: "position", label: "الترتيب", type: "number" },
  ],
};

/** Entry (as returned by the API) -> form strings. */
function toForm(kind: MemoryKind, entry: Record<string, unknown> | null): Record<string, string | boolean> {
  const out: Record<string, string | boolean> = {};
  for (const f of FIELDS[kind]) {
    const v = entry?.[f.name];
    if (f.name === "aliases" && kind === "characters")
      out[f.name] = ((v as { en: string; ar: string }[]) ?? []).map((a) => `${a.en}=${a.ar}`).join("\n");
    else if (Array.isArray(v)) out[f.name] = v.join(" | ");
    else if (f.type === "checkbox") out[f.name] = Boolean(v);
    else out[f.name] = v == null ? (f.type === "select" ? f.options![f.name === "gender" ? 2 : 1][0] : "") : String(v);
  }
  return out;
}

/** Form strings -> API body. */
function toBody(kind: MemoryKind, form: Record<string, string | boolean>): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  for (const f of FIELDS[kind]) {
    const v = form[f.name];
    if (f.name === "aliases" && kind === "characters") {
      body.aliases = String(v)
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean)
        .map((l) => {
          const [en, ...ar] = l.split("=");
          return { en: en.trim(), ar: ar.join("=").trim() };
        });
    } else if (f.name === "aliases" || f.name === "variants") {
      body[f.name] = String(v).split("|").map((s) => s.trim()).filter(Boolean);
    } else if (f.type === "number") {
      if (String(v).trim()) body[f.name] = Number(v);
    } else body[f.name] = v;
  }
  return body;
}

export default function EntryForm({
  kind,
  entry,
  title,
  onSubmit,
  onClose,
  error,
}: {
  kind: MemoryKind;
  entry: Record<string, unknown> | null;
  title: string;
  onSubmit: (body: Record<string, unknown>) => void;
  onClose: () => void;
  error?: string | null;
}) {
  const [form, setForm] = useState(() => toForm(kind, entry));
  const set = (name: string, value: string | boolean) => setForm((f) => ({ ...f, [name]: value }));
  const missing = FIELDS[kind].some((f) => f.required && !String(form[f.name]).trim());
  return (
    <Modal title={title} onClose={onClose}>
      {FIELDS[kind].map((f) => (
        <div className="field" key={f.name}>
          {f.type === "checkbox" ? (
            <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input type="checkbox" checked={Boolean(form[f.name])} onChange={(e) => set(f.name, e.target.checked)} />
              {f.label}
            </label>
          ) : (
            <>
              <label>{f.label}</label>
              {f.type === "select" ? (
                <select value={String(form[f.name])} onChange={(e) => set(f.name, e.target.value)}>
                  {f.options!.map(([v, l]) => (
                    <option key={v} value={v}>{l}</option>
                  ))}
                </select>
              ) : f.type === "textarea" ? (
                <textarea rows={3} value={String(form[f.name])} onChange={(e) => set(f.name, e.target.value)} />
              ) : (
                <input
                  className={f.type === "ltr" ? "ltr" : ""}
                  type={f.type === "number" ? "number" : "text"}
                  value={String(form[f.name])}
                  onChange={(e) => set(f.name, e.target.value)}
                />
              )}
              {f.hint && <span className="muted" style={{ fontSize: 12 }}>{f.hint}</span>}
            </>
          )}
        </div>
      ))}
      {error && <div className="error-box">{error}</div>}
      <div className="buttons">
        <button className="btn primary" disabled={missing} onClick={() => onSubmit(toBody(kind, form))}>
          حفظ
        </button>
        <button className="btn" onClick={onClose}>
          إلغاء
        </button>
      </div>
    </Modal>
  );
}
