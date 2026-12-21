import { useState } from "react";
import type { MemoryKind } from "../../api";
import Modal from "../../components/Modal";
import { tr } from "../../i18n";

type FieldType = "text" | "ltr" | "textarea" | "select" | "checkbox" | "number";
interface Field {
  name: string;
  label: string;
  type: FieldType;
  options?: [string, string][];
  required?: boolean;
  hint?: string;
}

const genders = (): [string, string][] => [
  ["male", tr("ذكر", "Male")],
  ["female", tr("أنثى", "Female")],
  ["unknown", tr("غير محدّد", "Unknown")],
];
const categories = (): [string, string][] => [
  ["place", tr("مكان", "Place")],
  ["term", tr("مصطلح", "Term")],
  ["title", tr("لقب", "Title")],
  ["item", tr("غرض", "Item")],
  ["other", tr("أخرى", "Other")],
];

/** The form fields of each kind of memory entry, labelled in the interface language. */
const fields = (): Record<MemoryKind, Field[]> => {
  const approved = tr("الترجمة المعتمدة", "Approved translation");
  const notes = tr("ملاحظات", "Notes");
  return {
    characters: [
      { name: "name_en", label: tr("الاسم الأصلي", "Original name"), type: "ltr", required: true },
      { name: "name_ar", label: approved, type: "text", required: true },
      { name: "gender", label: tr("الجنس", "Gender"), type: "select", options: genders() },
      {
        name: "aliases",
        label: tr("أسماء وألقاب أخرى", "Other names and titles"),
        type: "textarea",
        hint: tr("سطر لكل اسم: the old policeman=الشرطي العجوز", "One per line: the old policeman=الشرطي العجوز"),
      },
      { name: "description", label: tr("الصلة", "Relation"), type: "text" },
      { name: "notes", label: notes, type: "text" },
    ],
    glossary: [
      { name: "term_en", label: tr("المصطلح الأصلي", "Original term"), type: "ltr", required: true },
      { name: "term_ar", label: approved, type: "text", required: true },
      { name: "category", label: tr("النوع", "Type"), type: "select", options: categories() },
      {
        name: "aliases",
        label: tr("صيغ عربية أخرى مقبولة", "Other accepted Arabic forms"),
        type: "text",
        hint: tr("مفصولة بـ | مثل: كوابيس", "Separated by |, e.g. كوابيس"),
      },
      { name: "case_sensitive", label: tr("حسّاس لحالة الأحرف", "Case-sensitive"), type: "checkbox" },
      { name: "notes", label: notes, type: "text" },
    ],
    phrasebook: [
      { name: "phrase_en", label: tr("التعبير الأصلي", "Original phrase"), type: "ltr", required: true },
      { name: "variants", label: tr("الصيغ المصرّفة", "Inflected forms"), type: "ltr", hint: "shrug | shrugs | shrugging" },
      { name: "phrase_ar", label: tr("الترجمة المفضّلة", "Preferred translation"), type: "text", required: true },
      { name: "notes", label: notes, type: "ltr", hint: "adapt gender to subject" },
    ],
    style: [
      { name: "rule_ar", label: tr("القاعدة", "Rule"), type: "textarea", required: true },
      { name: "position", label: tr("الترتيب", "Order"), type: "number" },
    ],
  };
};

/** Entry (as returned by the API) -> form strings. */
function toForm(kind: MemoryKind, entry: Record<string, unknown> | null): Record<string, string | boolean> {
  const out: Record<string, string | boolean> = {};
  for (const f of fields()[kind]) {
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
  for (const f of fields()[kind]) {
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
  const missing = fields()[kind].some((f) => f.required && !String(form[f.name]).trim());
  return (
    <Modal title={title} onClose={onClose}>
      {fields()[kind].map((f) => (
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
          {tr("حفظ", "Save")}
        </button>
        <button className="btn" onClick={onClose}>
          {tr("إلغاء", "Cancel")}
        </button>
      </div>
    </Modal>
  );
}
