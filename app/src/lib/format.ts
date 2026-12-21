import { locale } from "../i18n";

/** File sizes with Latin digits: 8.2 GB. */
export function bytes(n: number | null | undefined): string {
  if (n == null) return "—";
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(n >= 1e8 ? 0 : 1)} MB`;
  return `${Math.max(0, Math.round(n / 1e3))} KB`;
}

/** A local timestamp from the engine (backups), e.g. "24 نوفمبر 2026، 9:00 ص". */
export const localDateTime = (iso: string): string =>
  new Intl.DateTimeFormat(locale(), { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));
