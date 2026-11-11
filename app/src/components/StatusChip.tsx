import type { Segment } from "../api";
import { CheckIcon } from "./Icons";

/** Status chip of a segment; warnings take precedence over the plain status. */
export default function StatusChip({ seg, translating }: { seg: Segment; translating?: boolean }) {
  if (translating) return <span className="pill outline">قيد الترجمة</span>;
  if (seg.status === "failed") return <span className="pill red" title={seg.error ?? ""}>تعذّرت الترجمة</span>;
  const chips = [];
  if (seg.status === "approved")
    chips.push(<span key="s" className="pill green"><CheckIcon size={12} /> معتمد</span>);
  else if (seg.status === "edited") chips.push(<span key="s" className="pill amber">عدّلتَه</span>);
  else if (seg.status === "machine_draft") chips.push(<span key="s" className="pill">مسودة آلية</span>);
  else chips.push(<span key="s" className="pill">لم يُترجم</span>);
  if (seg.glossary_warning?.length)
    chips.push(
      <span key="g" className="pill red" title={seg.glossary_warning.join("، ")}>
        تنبيه المسرد: {seg.glossary_warning.join("، ")}
      </span>,
    );
  if (seg.gender_warning?.length)
    chips.push(
      <span key="d" className="pill plum" title={seg.gender_warning.join("، ")}>
        تنبيه الجنس: {seg.gender_warning.join("، ")}
      </span>,
    );
  return <>{chips}</>;
}
