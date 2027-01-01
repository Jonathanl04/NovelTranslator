export type AddedModel = {
  model: string;
  provider: string;
};

export type OpenRouterProvider = {
  provider: string;
  name: string;
  /** Opt-in tiers this provider offers for the model, beyond default. */
  service_tiers: OptInServiceTier[];
};

/** A provider with its prices and the estimated cost of a chapter from past usage. */
export type OpenRouterProviderCost = OpenRouterProvider & {
  quantization: string;
  spot: boolean;
  /** Per-token prices in effect now. */
  prices: { prompt: number | null; completion: number | null; cache_read: number | null; cache_write: number | null };
  /** When the price changes by time of day, e.g. "2× Mon–Fri 01:00–04:00 UTC". */
  price_note: string;
  /** True while a time-of-day price is in effect, so cost_per_chapter differs from the usual. */
  price_override_now: boolean;
  cost_per_chapter: number | null;
  /** [cheapest, dearest] cost per chapter across time-of-day prices; null when the price is flat. */
  cost_range: [number, number] | null;
  /** provider: this provider's own history; model: this model's; all: every model's. */
  estimate_source: "provider" | "model" | "all";
  provider_chapters: number;
  provider_cache_hit_rate: number | null;
};

export type OpenRouterProviderCosts = {
  basis: {
    source: "model" | "all" | "none";
    chapters: number;
    models: string[];
    cache_hit_rate: number | null;
  };
  /** Cheapest first; providers without prices last. */
  providers: OpenRouterProviderCost[];
};

export type LlmBackend = "openrouter" | "codex";
export type ReasoningEffort = "none" | "low" | "medium" | "high";
export type ServiceTier = "default" | "flex" | "priority";
export type OptInServiceTier = Exclude<ServiceTier, "default">;
export type GlossaryStrategy = "full" | "rolling";

export type CodexAuth = {
  available: boolean;
  signed_in: boolean;
  status: "signed_out" | "pending" | "signed_in" | "error";
  account: { email: string; plan: string } | null;
  error: string;
};

export type CodexModel = {
  id: string;
  name: string;
  description: string;
  is_default: boolean;
};

export type CodexModels = {
  models: CodexModel[];
  fetched_at: number;
  stale: boolean;
  error: string;
};

export type CodexUsageWindow = {
  used_percent: number;
  remaining_percent: number;
  window_duration_mins: number | null;
  resets_at: number | null;
};

export type CodexRemainingUsage = {
  available: boolean;
  fetched_at: number;
  stale: boolean;
  error: string;
  plan: string | null;
  limit_name: string | null;
  primary: CodexUsageWindow | null;
  secondary: CodexUsageWindow | null;
  rate_limit_reached_type: string | null;
  credits: { balance: string | null; hasCredits: boolean; unlimited: boolean } | null;
  individual_limit: {
    limit: string;
    used: string;
    remainingPercent: number;
    resetsAt: number;
  } | null;
};

export type Config = {
  has_openrouter_api_key: boolean;
  openrouter_api_key_mask: string;
  translation_backend: LlmBackend;
  glossary_backend: LlmBackend;
  translation_reasoning_effort: ReasoningEffort;
  glossary_reasoning_effort: ReasoningEffort;
  translation_service_tier: ServiceTier;
  glossary_service_tier: ServiceTier;
  codex_fast_mode: boolean;
  codex_wait_for_limit_reset: boolean;
  codex_translation_model: string;
  codex_glossary_model: string;
  translation_model: string;
  translation_provider: string;
  glossary_model: string;
  glossary_provider: string;
  glossary_strategy: GlossaryStrategy;
  translation_concurrency: number;
  added_models: AddedModel[];
};

export type Chapter = {
  filename: string;
  title: string;
  translated: boolean;
  source_size: number;
  translated_size: number;
};

export type SourceEntry = {
  url: string;
  chapter_offset: number;
  since_chapter: number | null;
  added_at: number | null;
};

export type NovelMetadata = {
  name: string;
  translated_name: string;
  cover_url: string | null;
  source_url: string | null;
  /** The source site's synopsis, in the book's language. */
  description: string;
  /** Its English translation, or "" until it is translated. */
  translated_description: string;
  /** Book chapter number = source chapter number + chapter_offset. */
  chapter_offset: number;
  sources: SourceEntry[];
  chapter_count: number;
  translated_count: number;
  last_chapter_number: number;
  updated_at: number;
};

export type LibraryMetadata = {
  novels: string[];
  metadata: Record<string, NovelMetadata>;
};

export type ChapterDetail = {
  filename: string;
  source: string;
  translated: string;
  translated_exists: boolean;
};

export type GlossaryEntry = {
  source_term: string;
  english_term: string;
  category: string;
  gender_or_pronoun: string;
};

export type TranslationResult = {
  filename: string;
  translated: string;
  output_path: string;
  glossary: GlossaryEntry[];
};

export type ScrapeResult = {
  novel: string;
  source_url: string;
  output_dir: string;
  chapter_count: number;
  files: string[];
};

export type ScrapeState = {
  running: boolean;
  stage: "idle" | "queued" | "fetching" | "downloading" | "done" | "failed" | "cancelled";
  current: number;
  total: number;
  message: string;
  novel: string;
  result: ScrapeResult | null;
  error: string;
  /** A cancel was requested; the job stops after the chapter in progress. */
  cancelling: boolean;
  /** Each saved chapter is queued for bulk translation in this mode ("" = download only). */
  translate_mode?: DownloadTranslateMode;
  /** Chapters this download has queued for translation so far. */
  translate_queued?: number;
};

/** What happens to chapters as a download saves them. */
export type DownloadTranslateMode = "" | "full" | "only";

export type UsageBucket = {
  prompt_cache_hit_tokens: number;
  prompt_cache_miss_tokens: number;
  /** Prompt tokens written to the cache; not part of prompt_cache_miss_tokens. */
  prompt_cache_write_tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  cost_usd: number;
};

export type Usage = {
  total: UsageBucket;
  by_model: Record<string, UsageBucket>;
  codex_api_estimates: Record<string, number | null>;
};

export type BulkStatus = "pending" | "translating" | "done" | "failed" | "aborted";
export type BulkMode = "full" | "only" | "name";

/** What a translating chapter is doing right now; "limit" holds a request until a Codex usage window resets. */
export type BulkPhase = "glossary" | "waiting" | "translating" | "limit";

export type BulkItem = {
  filename: string;
  title: string;
  status: BulkStatus;
  mode?: BulkMode;
  message?: string;
  phase?: BulkPhase;
};

export type BulkTranslationState = {
  novel: string;
  running: boolean;
  aborted: boolean;
  items: BulkItem[];
  /** While chapters wait out a Codex usage limit: when they retry (Unix seconds). */
  limit_resume_at?: number;
  /** A download is still adding chapters to this queue. */
  following?: boolean;
};

export type QidianAuthState = {
  logged_in: boolean;
};

export type BrowserState = {
  url: string;
  title: string;
  tabs: number;
  qidian_logged_in: boolean;
  error?: string;
};

export type BrowserEvent =
  | { type: "mousemove" | "mousedown" | "mouseup"; x: number; y: number; button?: "left" | "middle" | "right"; clicks?: number }
  | { type: "wheel"; x: number; y: number; dx: number; dy: number }
  | { type: "type" | "text"; text: string }
  | { type: "press"; key: string }
  | { type: "goto"; url: string }
  | { type: "back" | "forward" | "reload" | "close_tab" }
  | { type: "resize"; width: number; height: number };
