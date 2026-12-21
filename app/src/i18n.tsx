/**
 * Interface language: Arabic (default, right to left) or English (left to right).
 *
 * Strings are written in place as pairs, `tr("المشاريع", "Projects")`, so each screen
 * keeps its wording next to its code and no key catalogue can drift. The choice is kept
 * in localStorage. Switching it remounts the screens (`LanguageRoot`), so every `tr()`
 * call runs again; edits waiting to be saved are in localStorage and are not lost.
 *
 * Only the interface changes: Arabic translations are always shown right to left
 * (`.ar-text`, `dir="rtl"`) and English sources left to right.
 */
import { Fragment, createContext, useContext, useState } from "react";

export type Lang = "ar" | "en";

const STORAGE_KEY = "lt.lang";

function stored(): Lang {
  try {
    return localStorage.getItem(STORAGE_KEY) === "en" ? "en" : "ar";
  } catch {
    return "ar";
  }
}

let current: Lang = stored();
apply(current);

function apply(lang: Lang) {
  const root = document.documentElement;
  root.lang = lang;
  root.dir = lang === "ar" ? "rtl" : "ltr";
  document.title = lang === "ar" ? "مترجم أدبي" : "Literary Translator";
}

/** The interface language now. */
export const lang = (): Lang => current;

/** The text for the interface language: Arabic first, then English. */
export const tr = (ar: string, en: string): string => (current === "ar" ? ar : en);

/** Locale for dates and numbers (Latin digits in both). */
export const locale = (): string => (current === "ar" ? "ar-u-nu-latn" : "en-GB");

const LangContext = createContext<{ lang: Lang; setLang: (l: Lang) => void }>({
  lang: current,
  setLang: () => {},
});

export function useLang() {
  return useContext(LangContext);
}

/** Holds the language and remounts its children when it changes. */
export function LanguageRoot({ children }: { children: React.ReactNode }) {
  const [value, setValue] = useState<Lang>(current);
  const setLang = (next: Lang) => {
    if (next === current) return;
    current = next;
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch {
      /* private mode: this session only */
    }
    apply(next);
    setValue(next);
  };
  return (
    <LangContext.Provider value={{ lang: value, setLang }}>
      <Fragment key={value}>{children}</Fragment>
    </LangContext.Provider>
  );
}

/** "العربية | English" switch, shown in the sidebar and in Settings. Compact (the
 * editor's narrow sidebar): one button that switches to the other language. */
export function LanguageSwitch({ compact = false }: { compact?: boolean }) {
  const { lang: value, setLang } = useLang();
  if (compact) {
    const other: Lang = value === "ar" ? "en" : "ar";
    return (
      <div className="lang-switch compact">
        <button lang={other} title={other === "en" ? "English" : "العربية"} onClick={() => setLang(other)}>
          {other === "en" ? "EN" : "ع"}
        </button>
      </div>
    );
  }
  return (
    <div className="lang-switch" role="group" aria-label="Language / اللغة">
      <button className={value === "ar" ? "active" : ""} lang="ar" onClick={() => setLang("ar")}>
        العربية
      </button>
      <button className={value === "en" ? "active" : ""} lang="en" onClick={() => setLang("en")}>
        English
      </button>
    </div>
  );
}
