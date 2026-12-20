// Internationalisation: a tiny context-based translator with English fallback.
// Locale files hold nested keys; `t("nav.dashboard")` resolves a dotted path.
import { createContext, createElement, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import en from "./locales/en.json";
import te from "./locales/te.json";
import hi from "./locales/hi.json";

export type Language = "en" | "te" | "hi";
export type TranslationParams = Record<string, string | number>;
type Messages = { [key: string]: string | Messages };

export const SUPPORTED_LANGUAGES: readonly Language[] = ["en", "te", "hi"];
export const DEFAULT_LANGUAGE: Language = "en";
export const LOCALES: Record<Language, Messages> = { en, te, hi };
const STORAGE_KEY = "ooc.language";

export function isLanguage(value: unknown): value is Language {
  return typeof value === "string" && (SUPPORTED_LANGUAGES as readonly string[]).includes(value);
}

function lookup(messages: Messages, key: string): string | undefined {
  let node: string | Messages | undefined = messages;
  for (const part of key.split(".")) {
    if (node === undefined || typeof node === "string") return undefined;
    node = node[part];
  }
  return typeof node === "string" ? node : undefined;
}

/** Replace `{name}` placeholders; unknown placeholders are left as-is. */
export function interpolate(template: string, params?: TranslationParams): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : match,
  );
}

/** Resolve a key in `language`, falling back to English, then to the key itself. */
export function translate(language: Language, key: string, params?: TranslationParams): string {
  const text = lookup(LOCALES[language], key) ?? lookup(LOCALES.en, key) ?? key;
  return interpolate(text, params);
}

export type TFunction = (key: string, params?: TranslationParams) => string;

interface I18nValue {
  language: Language;
  setLanguage: (language: Language) => void;
  t: TFunction;
}

const I18nContext = createContext<I18nValue>({
  language: DEFAULT_LANGUAGE,
  setLanguage: () => undefined,
  t: (key, params) => translate(DEFAULT_LANGUAGE, key, params),
});

function storedLanguage(): Language {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return isLanguage(value) ? value : DEFAULT_LANGUAGE;
  } catch {
    return DEFAULT_LANGUAGE;
  }
}

export function I18nProvider({ children, initialLanguage }: { children: ReactNode; initialLanguage?: Language }) {
  const [language, setLanguageState] = useState<Language>(() => initialLanguage ?? storedLanguage());

  useEffect(() => {
    document.documentElement.lang = language;
  }, [language]);

  const setLanguage = useCallback((next: Language) => {
    if (!isLanguage(next)) return;
    setLanguageState(next);
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // Storage unavailable (private mode); the choice still applies for this page.
    }
  }, []);

  const t = useCallback<TFunction>((key, params) => translate(language, key, params), [language]);
  const value = useMemo(() => ({ language, setLanguage, t }), [language, setLanguage, t]);
  return createElement(I18nContext.Provider, { value }, children);
}

/** Returns the translator for the active language. */
export function useT(): TFunction {
  return useContext(I18nContext).t;
}

/** Returns the active language and a setter (for the language selector). */
export function useLanguage(): Pick<I18nValue, "language" | "setLanguage"> {
  const { language, setLanguage } = useContext(I18nContext);
  return { language, setLanguage };
}
