import type {
  BrowserEvent,
  BrowserState,
  BulkItem,
  BulkTranslationState,
  Chapter,
  ChapterDetail,
  CodexAuth,
  CodexModels,
  CodexRemainingUsage,
  Config,
  DownloadTranslateMode,
  GlossaryEntry,
  LibraryMetadata,
  NovelMetadata,
  OpenRouterProvider,
  OpenRouterProviderCosts,
  QidianAuthState,
  ScrapeState,
  TranslationResult,
  Usage,
} from "./types";

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch {
    throw new Error("Could not connect to Novel Translator. Check your connection and try again.");
  }
  const text = await response.text();
  let data;
  try {
    data = JSON.parse(text);
    if (data === null || typeof data !== "object") throw new Error();
  } catch {
    throw new Error(`The server returned an unexpected response (HTTP ${response.status}). Check your connection or tunnel access, then retry.`);
  }
  if (!response.ok) {
    throw new Error(data.error || `Request failed: HTTP ${response.status}`);
  }
  return data as T;
}

async function requestWithRetry<T>(path: string, attempts = 3): Promise<T> {
  let lastError: unknown;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      return await request<T>(path);
    } catch (error) {
      lastError = error;
      if (attempt < attempts - 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 300 * 2 ** attempt));
      }
    }
  }
  throw lastError;
}

export const api = {
  revision: () => request<{ revision: number }>("/api/revision"),
  config: () => request<Config>("/api/config"),
  usage: () => request<Usage>("/api/usage"),
  resetUsage: () => request<Usage>("/api/usage", { method: "POST" }),
  saveConfig: (payload: {
    openrouter_api_key?: string;
    keep_existing_openrouter_key: boolean;
    translation_backend: Config["translation_backend"];
    glossary_backend: Config["glossary_backend"];
    translation_reasoning_effort: Config["translation_reasoning_effort"];
    glossary_reasoning_effort: Config["glossary_reasoning_effort"];
    translation_service_tier: Config["translation_service_tier"];
    glossary_service_tier: Config["glossary_service_tier"];
    codex_fast_mode: boolean;
    codex_wait_for_limit_reset: boolean;
    codex_translation_model: string;
    codex_glossary_model: string;
    translation_model: string;
    translation_provider: string;
    glossary_model: string;
    glossary_provider: string;
    glossary_strategy: Config["glossary_strategy"];
    translation_concurrency: number;
    added_models: Config["added_models"];
  }) => request<Config>("/api/config", { method: "POST", body: JSON.stringify(payload) }),
  openrouterProviders: (model: string) =>
    request<OpenRouterProvider[]>(`/api/openrouter/providers?model=${encodeURIComponent(model)}`),
  openrouterProviderCosts: (model: string) =>
    request<OpenRouterProviderCosts>(`/api/openrouter/provider-costs?model=${encodeURIComponent(model)}`),
  codexAuth: () => request<CodexAuth>("/api/codex/auth"),
  codexLogin: (deviceCode = false) =>
    request<{ auth_url?: string; verification_url?: string; user_code?: string; status: "pending" }>(
      `/api/codex/auth/login?device_code=${deviceCode}`,
      { method: "POST" },
    ),
  codexLogout: () => request<CodexAuth>("/api/codex/auth/logout", { method: "POST" }),
  codexModels: (refresh = false) =>
    request<CodexModels>(`/api/codex/models?refresh=${refresh}`),
  codexRemainingUsage: (refresh = false) =>
    request<CodexRemainingUsage>(`/api/codex/usage?refresh=${refresh}`),
  novels: () => request<string[]>("/api/novels"),
  libraryMetadata: () => requestWithRetry<LibraryMetadata>("/api/novels/metadata"),
  novel: (novel: string) =>
    request<NovelMetadata>(`/api/novel?novel=${encodeURIComponent(novel)}`),
  deleteNovel: (novel: string) =>
    request<{ deleted: string }>(`/api/novel?novel=${encodeURIComponent(novel)}`, { method: "DELETE" }),
  chapters: (novel: string) =>
    request<Chapter[]>(`/api/chapters?novel=${encodeURIComponent(novel)}`),
  scrape: (payload: {
    url: string;
    start: number;
    end: number;
    novel?: string;
    chapter_offset?: number;
    translate_mode?: DownloadTranslateMode;
  }) =>
    request<ScrapeState>("/api/scrape", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  setNovelSource: (payload: { novel: string; url: string; chapter_offset: number; since_chapter: number }) =>
    request<NovelMetadata>("/api/novel/source", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  scrapeState: () => request<ScrapeState>("/api/scrape"),
  cancelScrape: () => request<ScrapeState>("/api/scrape/cancel", { method: "POST" }),
  chapter: (novel: string, file: string) =>
    request<ChapterDetail>(
      `/api/chapter?novel=${encodeURIComponent(novel)}&file=${encodeURIComponent(file)}`
    ),
  deleteChapters: (novel: string, files: string[]) => {
    const params = new URLSearchParams({ novel });
    for (const file of files) params.append("file", file);
    return request<Chapter[]>(`/api/chapter?${params.toString()}`, { method: "DELETE" });
  },
  glossary: (novel: string) =>
    request<GlossaryEntry[]>(`/api/glossary?novel=${encodeURIComponent(novel)}`),
  exportEpubUrl: (novel: string) => `/api/export/epub?novel=${encodeURIComponent(novel)}`,
  saveGlossary: (novel: string, entries: GlossaryEntry[]) =>
    request<GlossaryEntry[]>("/api/glossary", {
      method: "POST",
      body: JSON.stringify({ novel, entries }),
    }),
  translate: (novel: string, file: string) =>
    request<TranslationResult>("/api/translate", {
      method: "POST",
      body: JSON.stringify({ novel, file }),
    }),
  translateOnly: (novel: string, file: string) =>
    request<TranslationResult>("/api/translate-only", {
      method: "POST",
      body: JSON.stringify({ novel, file }),
    }),
  bulkTranslation: (novel: string) =>
    request<BulkTranslationState>(`/api/bulk-translate?novel=${encodeURIComponent(novel)}`),
  startBulkTranslation: (novel: string, items: BulkItem[]) =>
    request<BulkTranslationState>("/api/bulk-translate", {
      method: "POST",
      body: JSON.stringify({ novel, items }),
    }),
  abortBulkTranslation: (novel: string) =>
    request<BulkTranslationState>("/api/bulk-translate/abort", {
      method: "POST",
      body: JSON.stringify({ novel }),
    }),
  qidianAuth: () => request<QidianAuthState>("/api/qidian-auth"),
  qidianSetCookies: (cookies: string) =>
    request<QidianAuthState>("/api/qidian-auth", {
      method: "POST",
      body: JSON.stringify({ action: "set_cookies", cookies }),
    }),
  qidianLogout: () =>
    request<QidianAuthState>("/api/qidian-auth", {
      method: "POST",
      body: JSON.stringify({ action: "logout" }),
    }),
  browserEvents: (events: BrowserEvent[]) =>
    request<BrowserState>("/api/browser/events", {
      method: "POST",
      body: JSON.stringify({ events }),
    }),
};
