import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { displayed, type Segment } from "../../api";
import { CheckIcon, RefreshIcon, TrashIcon } from "../../components/Icons";
import StatusChip from "../../components/StatusChip";
import { AUTOSAVE_IDLE_MS } from "../../config";
import { tr } from "../../i18n";

const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Highlight approved Arabic names/terms in a translation. */
function highlight(text: string, forms: string[]): React.ReactNode {
  if (!forms.length || !text) return text;
  const re = new RegExp(`(${forms.map(escapeRe).join("|")})`, "g");
  return text.split(re).map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part));
}

export interface RowProps {
  seg: Segment;
  selected: boolean;
  editing: boolean;
  translating: boolean;
  unsaved: boolean;
  forms: string[];
  alternatives: { text: string; model: string | null }[];
  onSelect: () => void;
  onEdit: () => void;
  onStopEdit: () => void;
  onSave: (text: string) => void;
  onApprove: (text?: string) => void;
  onRetranslate: () => void;
  onDelete: () => void;
  number: number; // 1-based, shown in the circle (screen 6)
}

function Editor({ seg, onSave, onApprove, onStopEdit }: Pick<RowProps, "seg" | "onSave" | "onApprove" | "onStopEdit">) {
  const original = useRef(displayed(seg));
  const lastSaved = useRef(displayed(seg));
  const closing = useRef(false);
  const timer = useRef<number | undefined>(undefined);
  const area = useRef<HTMLTextAreaElement>(null);
  const [draft, setDraft] = useState(displayed(seg));

  useLayoutEffect(() => {
    const el = area.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${el.scrollHeight + 2}px`;
    }
  }, [draft]);

  useEffect(() => {
    const el = area.current;
    el?.focus();
    el?.setSelectionRange(el.value.length, el.value.length);
    return () => window.clearTimeout(timer.current);
  }, []);

  const commit = (text: string) => {
    window.clearTimeout(timer.current);
    if (text !== lastSaved.current) {
      lastSaved.current = text;
      onSave(text);
    }
  };

  return (
    <textarea
      ref={area}
      className="ar"
      dir="rtl"
      value={draft}
      onChange={(e) => {
        const text = e.target.value;
        setDraft(text);
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => commit(text), AUTOSAVE_IDLE_MS);
      }}
      onBlur={() => {
        if (closing.current) return;
        commit(draft);
        onStopEdit();
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          closing.current = true;
          window.clearTimeout(timer.current);
          if (lastSaved.current !== original.current) onSave(original.current); // undo autosaves
          onStopEdit();
        } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          e.stopPropagation();
          closing.current = true;
          window.clearTimeout(timer.current);
          onApprove(draft !== lastSaved.current ? draft : undefined);
          onStopEdit();
        }
      }}
    />
  );
}

export default function SegmentRow(p: RowProps) {
  const { seg } = p;
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (p.selected) ref.current?.scrollIntoView({ block: "center" });
  }, [p.selected]);
  const text = displayed(seg);
  const isHeading = seg.kind === "heading";

  return (
    <div className="seg-line">
    <span className={`seg-num ${p.selected ? "on" : ""}`}>{p.number}</span>
    <div
      ref={ref}
      className={`seg ${p.selected ? "selected" : ""} ${p.translating ? "translating" : ""}`}
      onClick={p.selected ? undefined : p.onSelect}
      data-segment={seg.id}
    >
      <div>
        {p.editing ? (
          <Editor seg={seg} onSave={p.onSave} onApprove={p.onApprove} onStopEdit={p.onStopEdit} />
        ) : (
          <div
            className={`ar ${text ? "" : "empty-text"}`}
            style={isHeading ? { fontWeight: 700 } : undefined}
            onClick={(e) => {
              if (!p.translating) {
                e.stopPropagation();
                p.onSelect();
                p.onEdit();
              }
            }}
            title={tr("انقر للتعديل", "Click to edit")}
          >
            {text ? highlight(text, p.forms) : p.translating ? "…" : tr("لم يُترجم بعد — انقر لكتابة الترجمة", "Not translated yet — click to write the translation")}
          </div>
        )}
        <div className="actions">
          <StatusChip seg={seg} translating={p.translating} />
          {p.unsaved && <span className="unsaved-dot" title={tr("غير محفوظ بعد", "Not saved yet")} />}
          {p.selected && !p.translating && (
            <>
              <span style={{ flex: 1 }} />
              <button className="btn small" onClick={p.onRetranslate}>
                <RefreshIcon /> {tr("إعادة الترجمة", "Retranslate")}
              </button>
              {seg.status !== "approved" && text && (
                <button className="btn primary small" onClick={() => p.onApprove()}>
                  <CheckIcon /> {tr("اعتماد", "Approve")}
                </button>
              )}
            </>
          )}
        </div>
      </div>
      <div className="src ltr" style={isHeading ? { fontWeight: 700 } : undefined}>
        {seg.source_text}
      </div>
      {p.selected && p.alternatives.length > 0 && (
        <div className="alternatives">
          <div className="label">{tr("ترجمات بديلة", "Alternative translations")}</div>
          {p.alternatives.map((a, i) => (
            <button key={i} className="alt" onClick={() => p.onSave(a.text)}>
              {a.text}
              {a.model && <small className="ltr ui-start">{a.model}</small>}
            </button>
          ))}
        </div>
      )}
    </div>
    <button className="btn small icon-danger seg-del" title={tr("حذف المقطع", "Delete section")} onClick={p.onDelete}>
      <TrashIcon />
    </button>
    </div>
  );
}
