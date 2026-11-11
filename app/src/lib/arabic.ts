/** Arabic wording helpers: number agreement and relative dates. */

/** "فصل" with the right form for n: فصل واحد / فصلان / 3 فصول / 11 فصلاً. */
export function chapters(n: number): string {
  if (n === 0) return "لا فصول";
  if (n === 1) return "فصل واحد";
  if (n === 2) return "فصلان";
  if (n <= 10) return `${n} فصول`;
  return `${n} فصلاً`;
}

export function segments(n: number): string {
  if (n === 1) return "مقطع واحد";
  if (n === 2) return "مقطعان";
  if (n <= 10) return `${n} مقاطع`;
  return `${n} مقطعاً`;
}

/** "اليوم" / "أمس" / "منذ 3 أيام" from an engine timestamp (UTC, "YYYY-MM-DD HH:MM:SS"). */
export function relativeDay(utc: string): string {
  const then = new Date(utc.replace(" ", "T") + "Z");
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const days = Math.ceil((startOfToday.getTime() - then.getTime()) / 86_400_000);
  if (days <= 0) return "اليوم";
  if (days === 1) return "أمس";
  if (days === 2) return "منذ يومين";
  if (days <= 10) return `منذ ${days} أيام`;
  return then.toLocaleDateString("ar");
}

export function timeOf(utc: string): string {
  const d = new Date(utc.replace(" ", "T") + "Z");
  return d.toLocaleString("ar", { dateStyle: "medium", timeStyle: "short" });
}

// Arabic month names with Latin digits, as in the design: "11 نوفمبر 2026".
const DATE = new Intl.DateTimeFormat("ar-u-nu-latn", { day: "numeric", month: "long", year: "numeric" });

export function dateOf(utc: string): string {
  return DATE.format(new Date(utc.replace(" ", "T") + "Z"));
}

/** Label of a chapter's source for the chapter table. */
export function sourceLabel(type: string | null, pages: number): string {
  switch (type) {
    case "text":
      return "نص مكتوب";
    case "txt":
      return "TXT";
    case "docx":
      return "DOCX";
    case "epub":
      return "EPUB";
    case "pdf":
      return pages > 1 ? `PDF (${pagesLabel(pages)})` : "PDF";
    case "image":
      return pages > 1 ? `صور (${pagesLabel(pages)})` : "صورة";
    case "mixed":
      return `ملفات متعددة (${pagesLabel(pages)})`;
    default:
      return "—";
  }
}

export function pagesLabel(n: number): string {
  if (n === 1) return "صفحة واحدة";
  if (n === 2) return "صفحتان";
  if (n <= 10) return `${n} صفحات`;
  return `${n} صفحة`;
}
