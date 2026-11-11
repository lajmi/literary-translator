import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import { post } from "../api";
import { PlusIcon, TrashIcon } from "./Icons";
import Modal from "./Modal";

/**
 * Add a chapter by typing (or pasting) the English text, section by section.
 * A section may hold several paragraphs separated by blank lines; each paragraph
 * becomes a segment, as with an imported file.
 */
export default function TextChapterDialog({ projectId, onClose }: { projectId: number; onClose: () => void }) {
  const [title, setTitle] = useState("");
  const [sections, setSections] = useState<string[]>([""]);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const create = useMutation({
    mutationFn: () =>
      post<{ id: number }>("/chapters/text", { project_id: projectId, title: title.trim(), sections }),
    onSuccess: (ch) => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      onClose();
      navigate(`/editor/${projectId}/${ch.id}`);
    },
  });
  const setSection = (i: number, text: string) => setSections((s) => s.map((x, j) => (j === i ? text : x)));
  const filled = sections.filter((s) => s.trim()).length;

  return (
    <Modal title="إضافة فصل بالكتابة" onClose={onClose} wide>
      <div className="field">
        <label>عنوان الفصل</label>
        <input value={title} onChange={(e) => setTitle(e.target.value)} autoFocus placeholder="الفصل 2" />
      </div>
      <p className="muted" style={{ marginTop: 0 }}>
        اكتب النص الأصلي أو الصقه قسماً قسماً. القسم الذي يحوي أكثر من فقرة (مفصولة بسطر فارغ) يُقسَّم إلى مقاطع.
      </p>
      {sections.map((text, i) => (
        <div className="field" key={i}>
          <div className="toolbar" style={{ justifyContent: "space-between" }}>
            <label>القسم {i + 1}</label>
            {sections.length > 1 && (
              <button
                className="btn ghost small"
                title="حذف القسم"
                onClick={() => setSections((s) => s.filter((_, j) => j !== i))}
              >
                <TrashIcon />
              </button>
            )}
          </div>
          <textarea
            className="ltr en"
            rows={4}
            value={text}
            onChange={(e) => setSection(i, e.target.value)}
            placeholder="It was a dark and stormy night…"
          />
        </div>
      ))}
      <button className="btn small" onClick={() => setSections((s) => [...s, ""])}>
        <PlusIcon size={14} /> إضافة قسم
      </button>
      {create.error && <div className="error-box">{create.error.message}</div>}
      <div className="buttons">
        <button
          className="btn primary"
          disabled={!title.trim() || !filled || create.isPending}
          onClick={() => create.mutate()}
        >
          {create.isPending ? "جارٍ الحفظ…" : `إنشاء الفصل (${filled} ${filled === 1 ? "قسم" : "أقسام"})`}
        </button>
        <button className="btn" onClick={onClose}>
          إلغاء
        </button>
      </div>
    </Modal>
  );
}
