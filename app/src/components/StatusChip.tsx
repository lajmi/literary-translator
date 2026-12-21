import type { Segment } from "../api";
import { CheckIcon } from "./Icons";
import { tr } from "../i18n";

/** Status chip of a segment; warnings take precedence over the plain status. */
export default function StatusChip({ seg, translating }: { seg: Segment; translating?: boolean }) {
  if (translating) return <span className="pill outline">{tr("قيد الترجمة", "Translating")}</span>;
  if (seg.status === "failed") return <span className="pill red" title={seg.error ?? ""}>{tr("تعذّرت الترجمة", "Translation failed")}</span>;
  const chips = [];
  if (seg.status === "approved")
    chips.push(<span key="s" className="pill green"><CheckIcon size={12} /> {tr("معتمد", "Approved")}</span>);
  else if (seg.status === "edited") chips.push(<span key="s" className="pill amber">{tr("عدّلتَه", "Edited")}</span>);
  else if (seg.status === "machine_draft") chips.push(<span key="s" className="pill">{tr("مسودة آلية", "Machine draft")}</span>);
  else chips.push(<span key="s" className="pill">{tr("لم يُترجم", "Not translated")}</span>);
  if (seg.glossary_warning?.length)
    chips.push(
      <span key="g" className="pill red" title={seg.glossary_warning.join(tr("، ", ", "))}>
        {tr("تنبيه المسرد", "Glossary warning")}: {seg.glossary_warning.join(tr("، ", ", "))}
      </span>,
    );
  if (seg.gender_warning?.length)
    chips.push(
      <span key="d" className="pill plum" title={seg.gender_warning.join(tr("، ", ", "))}>
        {tr("تنبيه الجنس", "Gender warning")}: {seg.gender_warning.join(tr("، ", ", "))}
      </span>,
    );
  return <>{chips}</>;
}
