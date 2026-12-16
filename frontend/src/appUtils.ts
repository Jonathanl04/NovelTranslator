import type { Chapter, DownloadTranslateMode, GlossaryEntry, NovelMetadata } from "@/types";

export const SELECTED_NOVEL_STORAGE_KEY = "novel-translator:selected-novel";
const READING_PROGRESS_STORAGE_KEY = "novel-translator:reading-progress";
const RECENT_BOOKS_STORAGE_KEY = "novel-translator:recent-books";
const READER_PREFS_STORAGE_KEY = "novel-translator:reader-prefs";
const DOWNLOAD_TRANSLATE_MODE_STORAGE_KEY = "novel-translator:download-translate-mode";
const MAX_RECENT_BOOKS = 8;

export type BookTab = "chapters" | "sources" | "glossary";

type ReadingProgress = {
  chapter: string;
  scrollTop: number;
};

function readStorage(key: string) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // Storage can be unavailable (private mode, quota); progress is a convenience.
  }
}

function parseReadingProgress(value: string | null): ReadingProgress | null {
  try {
    const stored: unknown = JSON.parse(value || "null");
    if (!stored || typeof stored !== "object") return null;
    const progress = stored as Partial<ReadingProgress>;
    if (typeof progress.chapter !== "string" || typeof progress.scrollTop !== "number" || !Number.isFinite(progress.scrollTop)) return null;
    return { chapter: progress.chapter, scrollTop: Math.max(0, progress.scrollTop) };
  } catch {
    return null;
  }
}

export function getReadingProgress(novel: string): ReadingProgress | null {
  return parseReadingProgress(readStorage(`${READING_PROGRESS_STORAGE_KEY}:${novel}`));
}

export function saveReadingProgress(novel: string, progress: ReadingProgress) {
  writeStorage(`${READING_PROGRESS_STORAGE_KEY}:${novel}`, JSON.stringify(progress));
}

export function clearReadingProgress(novel: string) {
  writeStorage(`${READING_PROGRESS_STORAGE_KEY}:${novel}`, null);
}

export function getStoredNovel() {
  return readStorage(SELECTED_NOVEL_STORAGE_KEY) || "";
}

export function storeNovel(novel: string) {
  writeStorage(SELECTED_NOVEL_STORAGE_KEY, novel || null);
}

export function getRecentBooks(): string[] {
  try {
    const stored: unknown = JSON.parse(readStorage(RECENT_BOOKS_STORAGE_KEY) || "[]");
    return Array.isArray(stored) ? stored.filter((item): item is string => typeof item === "string") : [];
  } catch {
    return [];
  }
}

export function pushRecentBook(novel: string) {
  const next = [novel, ...getRecentBooks().filter((item) => item !== novel)].slice(0, MAX_RECENT_BOOKS);
  writeStorage(RECENT_BOOKS_STORAGE_KEY, JSON.stringify(next));
  return next;
}

export function forgetRecentBook(novel: string) {
  const next = getRecentBooks().filter((item) => item !== novel);
  writeStorage(RECENT_BOOKS_STORAGE_KEY, JSON.stringify(next));
  return next;
}

export type ReaderPrefs = {
  font: "serif" | "sans";
  size: number;
  width: "narrow" | "comfort" | "wide";
  spacing: "compact" | "normal" | "relaxed";
  showRaw: boolean;
};

export const defaultReaderPrefs: ReaderPrefs = {
  font: "serif",
  size: 19,
  width: "comfort",
  spacing: "normal",
  showRaw: false,
};

export function getReaderPrefs(): ReaderPrefs {
  try {
    const stored: unknown = JSON.parse(readStorage(READER_PREFS_STORAGE_KEY) || "{}");
    return { ...defaultReaderPrefs, ...(stored && typeof stored === "object" ? stored : {}) };
  } catch {
    return defaultReaderPrefs;
  }
}

export function saveReaderPrefs(prefs: ReaderPrefs) {
  writeStorage(READER_PREFS_STORAGE_KEY, JSON.stringify(prefs));
}

/** Whether downloads also translate chapters as they arrive, remembered between visits. */
export function getDownloadTranslateMode(): DownloadTranslateMode {
  const stored = readStorage(DOWNLOAD_TRANSLATE_MODE_STORAGE_KEY);
  return stored === "full" ? stored : "";
}

export function saveDownloadTranslateMode(mode: DownloadTranslateMode) {
  writeStorage(DOWNLOAD_TRANSLATE_MODE_STORAGE_KEY, mode || null);
}

export function cleanGlossary(entries: GlossaryEntry[]) {
  return entries
    .map((entry) => ({
      source_term: entry.source_term.trim(),
      english_term: entry.english_term.trim(),
      category: entry.category.trim(),
      gender_or_pronoun: entry.gender_or_pronoun,
    }))
    .filter((entry) => entry.source_term && entry.english_term);
}

export function bookPath(book: string, tab: BookTab = "chapters") {
  const params = new URLSearchParams({ book });
  if (tab !== "chapters") params.set("tab", tab);
  return `/book?${params.toString()}`;
}

export function readPath(book: string, chapter?: string) {
  const params = new URLSearchParams({ book });
  if (chapter) params.set("chapter", chapter);
  return `/read?${params.toString()}`;
}

export function preferredChapter(novel: string, chapters: Chapter[]) {
  const progress = getReadingProgress(novel);
  return chapters.find((chapter) => chapter.filename === progress?.chapter) || chapters[0];
}

export function chapterNumber(filename: string) {
  return Number(filename.match(/^(\d+)/)?.[1] || 0);
}

export function displayTitle(metadata: NovelMetadata | undefined | null, name: string) {
  return metadata?.translated_name || name;
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function decodeContentDispositionFilename(disposition: string) {
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  if (encoded) return decodeURIComponent(encoded);
  return disposition.match(/filename="?([^";]+)"?/i)?.[1] || "";
}

export const SUPPORTED_SITES = ["69shuba.com", "twkan.com", "uukanshu.cc", "bookto##.com", "qidian.com"];

export function sourceHost(url: string | null | undefined) {
  if (!url) return "";
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

/** Identifies a book page across http/https, www and Bookto domain moves. */
export function sourceKey(url: string) {
  try {
    const parsed = new URL(url.trim());
    const host = parsed.hostname.replace(/^www\./, "").replace(/^bookto\d+\.com$/, "bookto.com");
    return `${host}${parsed.pathname.replace(/\/+$/, "")}${parsed.search}`;
  } catch {
    return url.trim();
  }
}

export function isSupportedSource(url: string) {
  const host = sourceHost(url);
  return (
    ["69shuba.com", "twkan.com", "uukanshu.cc", "qidian.com"].includes(host) || /^bookto\d+\.com$/.test(host)
  );
}

export function formatInteger(value: number) {
  return new Intl.NumberFormat().format(value);
}
