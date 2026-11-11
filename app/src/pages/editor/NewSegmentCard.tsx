import { useState } from "react";

/**
 * Screen 6: a new section inserted between two others. English source on one side;
 * on the Arabic side the user may write their own translation, or leave it empty
 * and have it translated.
 */
export default function NewSegmentCard({
  number,
  busy,
  error,
  onSave,
  onCancel,
}: {
  number: number;
  busy: boolean;
  error?: string | null;
  onSave: (source: string, translation: string, translate: boolean) => void;
  onCancel: () => void;
}) {
  const [source, setSource] = useState("");
  const [arabic, setArabic] = useState("");
  const ready = source.trim() !== "" && !busy;
  const keys = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") onCancel();
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && ready) onSave(source, arabic, !arabic.trim());
  };
  return (
    <div className="seg-line">
      <span className="seg-num">{number}</span>
      <div className="seg new-seg" onKeyDown={keys}>
        <div>
          <div className="new-hint">مقطع جديد: اكتب النص الإنجليزي، ثم ترجمه أو اكتب ترجمتك مباشرة.</div>
          <textarea
            className="ar"
            dir="rtl"
            rows={2}
            value={arabic}
            placeholder="—"
            aria-label="الترجمة العربية (اختياري)"
            onChange={(e) => setArabic(e.target.value)}
          />
        </div>
        <div>
          <textarea
            className="ltr en new-src"
            rows={3}
            autoFocus
            value={source}
            placeholder="Type the English text of the new section here…"
            onChange={(e) => setSource(e.target.value)}
          />
        </div>
        <div className="new-actions">
          {error && <div className="error-box">{error}</div>}
          <div className="toolbar">
            {arabic.trim() ? (
              <button className="btn primary small" disabled={!ready} onClick={() => onSave(source, arabic, false)}>
                إضافة بترجمتي
              </button>
            ) : (
              <button className="btn primary small" disabled={!ready} onClick={() => onSave(source, "", true)}>
                إضافة وترجمة
              </button>
            )}
            {!arabic.trim() && (
              <button className="btn small" disabled={!ready} onClick={() => onSave(source, "", false)}>
                إضافة فقط
              </button>
            )}
            <button className="btn small ghost" onClick={onCancel}>
              إلغاء
            </button>
          </div>
        </div>
      </div>
      <span className="seg-del-space" />
    </div>
  );
}
