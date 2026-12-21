import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get, type SourcePage } from "../../api";
import Modal from "../../components/Modal";
import { apiBase } from "../../config";
import { tr } from "../../i18n";

export function useSources(chapterId: number) {
  return useQuery({
    queryKey: ["sources", chapterId],
    queryFn: () => get<SourcePage[]>(`/chapters/${chapterId}/sources`),
    enabled: !!chapterId,
  });
}

/** Original pages of a chapter imported from images. */
export default function SourcesModal({ chapterId, onClose }: { chapterId: number; onClose: () => void }) {
  const pages = (useSources(chapterId).data ?? []).filter((p) => p.has_image);
  const [current, setCurrent] = useState(0);
  const page = pages[current];
  return (
    <Modal title={tr("الصفحات الأصلية", "Original pages")} onClose={onClose} wide>
      {pages.length > 1 && (
        <div className="toolbar" style={{ flexWrap: "wrap", marginBottom: 12 }}>
          {pages.map((p, i) => (
            <button key={p.page_no} className={`btn small ${i === current ? "primary" : ""}`} onClick={() => setCurrent(i)}>
              {p.page_no}
            </button>
          ))}
        </div>
      )}
      {page && (
        <>
          <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
            <bdi>{page.original_name}</bdi> · {page.method === "ocr" ? tr("قرأها نموذج الرؤية", "Read by the vision model") : tr("نص مستخرج من الملف", "Text extracted from the file")}
          </div>
          <img
            src={`${apiBase()}/chapters/${chapterId}/sources/${page.page_no}/image`}
            alt={`page ${page.page_no}`}
            style={{ width: "100%", border: "1px solid var(--border)", borderRadius: 8 }}
          />
        </>
      )}
      <div className="buttons">
        <button className="btn" onClick={onClose}>
          {tr("إغلاق", "Close")}
        </button>
      </div>
    </Modal>
  );
}
