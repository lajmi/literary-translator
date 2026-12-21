/** Wording helpers in the interface language: number agreement and relative dates. */
import { locale, tr } from "../i18n";

/** "فصل" with the right form for n: فصل واحد / فصلان / 3 فصول / 11 فصلاً. */
export function chapters(n: number): string {
  if (n === 0) return tr("لا فصول", "no chapters");
  if (n === 1) return tr("فصل واحد", "1 chapter");
  if (n === 2) return tr("فصلان", "2 chapters");
  if (n <= 10) return tr(`${n} فصول`, `${n} chapters`);
  return tr(`${n} فصلاً`, `${n} chapters`);
}

export function segments(n: number): string {
  if (n === 1) return tr("مقطع واحد", "1 section");
  if (n === 2) return tr("مقطعان", "2 sections");
  if (n <= 10) return tr(`${n} مقاطع`, `${n} sections`);
  return tr(`${n} مقطعاً`, `${n} sections`);
}

/** "اليوم" / "أمس" / "منذ 3 أيام" from an engine timestamp (UTC, "YYYY-MM-DD HH:MM:SS"). */
export function relativeDay(utc: string): string {
  const then = new Date(utc.replace(" ", "T") + "Z");
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const days = Math.ceil((startOfToday.getTime() - then.getTime()) / 86_400_000);
  if (days <= 0) return tr("اليوم", "today");
  if (days === 1) return tr("أمس", "yesterday");
  if (days === 2) return tr("منذ يومين", "2 days ago");
  if (days <= 10) return tr(`منذ ${days} أيام`, `${days} days ago`);
  return then.toLocaleDateString(locale());
}

export function timeOf(utc: string): string {
  const d = new Date(utc.replace(" ", "T") + "Z");
  return d.toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" });
}

/** Month names with Latin digits, as in the design: "11 نوفمبر 2026" / "11 November 2026". */
export function dateOf(utc: string): string {
  const format = new Intl.DateTimeFormat(locale(), { day: "numeric", month: "long", year: "numeric" });
  return format.format(new Date(utc.replace(" ", "T") + "Z"));
}

/** Label of a chapter's source for the chapter table. */
export function sourceLabel(type: string | null, pages: number): string {
  switch (type) {
    case "text":
      return tr("نص مكتوب", "Typed text");
    case "parallel":
      return tr("مع ترجمتي", "With my translation");
    case "txt":
      return "TXT";
    case "docx":
      return "DOCX";
    case "image":
      return pages > 1 ? tr(`صور (${pagesLabel(pages)})`, `Images (${pagesLabel(pages)})`) : tr("صورة", "Image");
    case "mixed":
      return tr(`ملفات متعددة (${pagesLabel(pages)})`, `Several files (${pagesLabel(pages)})`);
    default:
      return "—";
  }
}

export function pagesLabel(n: number): string {
  if (n === 1) return tr("صفحة واحدة", "1 page");
  if (n === 2) return tr("صفحتان", "2 pages");
  if (n <= 10) return tr(`${n} صفحات`, `${n} pages`);
  return tr(`${n} صفحة`, `${n} pages`);
}
