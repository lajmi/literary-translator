import { useState } from "react";

/** Inline form for a new segment's English source text. */
export default function AddSegmentForm({
  label,
  busy,
  error,
  onSave,
  onCancel,
}: {
  label: string;
  busy: boolean;
  error?: string | null;
  onSave: (text: string) => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState("");
  return (
    <div className="seg selected" style={{ display: "block", cursor: "default" }}>
      <div className="muted" style={{ fontSize: 12.5, fontWeight: 600, marginBottom: 8 }}>{label}</div>
      <textarea
        className="ltr en"
        rows={3}
        autoFocus
        value={text}
        placeholder="English source text…"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") onCancel();
          if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && text.trim()) onSave(text);
        }}
        style={{ width: "100%", border: "1px solid var(--border-strong)", borderRadius: 8, padding: "8px 10px", fontSize: 15 }}
      />
      {error && <div className="error-box">{error}</div>}
      <div className="toolbar" style={{ marginTop: 8 }}>
        <button className="btn primary small" disabled={!text.trim() || busy} onClick={() => onSave(text)}>
          إضافة
        </button>
        <button className="btn small" onClick={onCancel}>
          إلغاء
        </button>
        <span className="muted" style={{ fontSize: 12 }}>يُضاف المقطع غير مترجَم؛ ترجمه بزر «إعادة الترجمة» أو «ترجمة باقي الفصل».</span>
      </div>
    </div>
  );
}
