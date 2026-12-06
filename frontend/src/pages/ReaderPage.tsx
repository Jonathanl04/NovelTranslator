import { memo, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { Dialog, Popover } from "radix-ui";
import { ArrowLeft, ChevronLeft, ChevronRight, List, Loader2, Menu, Minus, Plus, Search, Trash2, Type, WandSparkles, X } from "lucide-react";
import { api } from "@/api";
import { EmptyState, Page, PageSpinner } from "@/components/Page";
import { Button } from "@/components/ui/button";
import {
  bookPath,
  chapterNumber,
  displayTitle,
  errorMessage,
  getReaderPrefs,
  getReadingProgress,
  preferredChapter,
  readPath,
  saveReaderPrefs,
  saveReadingProgress,
  type ReaderPrefs,
} from "@/appUtils";
import { cn } from "@/lib/utils";
import { useBook } from "@/state/book";
import { useOpenNav } from "@/state/nav";
import type { Chapter, ChapterDetail } from "@/types";

const WIDTHS: Record<ReaderPrefs["width"], string> = { narrow: "36rem", comfort: "44rem", wide: "56rem" };
const LEADING: Record<ReaderPrefs["spacing"], string> = { compact: "1.6", normal: "1.85", relaxed: "2.1" };

// Recently opened chapters, keyed by their sizes so a new translation
// invalidates the entry without an explicit refresh.
const chapterCache = new Map<string, Promise<ChapterDetail>>();
const CHAPTER_CACHE_SIZE = 24;

function chapterKey(novel: string, chapter: Chapter) {
  return `${novel}\u0000${chapter.filename}\u0000${chapter.source_size}\u0000${chapter.translated_size}`;
}

function loadChapter(novel: string, chapter: Chapter) {
  const key = chapterKey(novel, chapter);
  let pending = chapterCache.get(key);
  if (!pending) {
    pending = api.chapter(novel, chapter.filename);
    pending.catch(() => chapterCache.delete(key));
    chapterCache.set(key, pending);
    while (chapterCache.size > CHAPTER_CACHE_SIZE) chapterCache.delete(chapterCache.keys().next().value!);
  }
  return pending;
}

function splitParagraphs(text: string) {
  return text
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

export function ReaderPage() {
  const [searchParams] = useSearchParams();
  const routeBook = searchParams.get("book") || "";
  const routeChapter = searchParams.get("chapter") || "";
  const book = useBook();

  if (!routeBook) return <Navigate to="/books" replace />;
  if (book.novel !== routeBook || !book.chaptersLoaded) return <PageSpinner />;
  if (book.loadError) {
    return (
      <Page>
        <EmptyState
          icon={<List />}
          title="This book could not be opened"
          description={book.loadError}
          action={
            <Button type="button" onClick={book.retryLoad}>Retry loading</Button>
          }
        />
      </Page>
    );
  }
  if (book.chapters.length === 0) {
    return (
      <Page>
        <EmptyState
          icon={<List />}
          title="No chapters to read yet"
          description="Download chapters from this book's Sources tab."
          action={
            <Button asChild variant="outline">
              <Link to={bookPath(book.novel, "sources")}>Open sources</Link>
            </Button>
          }
        />
      </Page>
    );
  }
  const index = book.chapters.findIndex((chapter) => chapter.filename === routeChapter);
  if (index < 0) {
    return <Navigate to={readPath(book.novel, preferredChapter(book.novel, book.chapters)?.filename)} replace />;
  }
  return <ReaderView key={routeChapter} index={index} />;
}

function ReaderView({ index }: { index: number }) {
  const { novel, metadata, chapters, busy, itemByFile, runTranslate, deleteChapters } = useBook();
  const navigate = useNavigate();
  const openNav = useOpenNav();
  const chapter = chapters[index];
  const previous = chapters[index - 1];
  const next = chapters[index + 1];
  const [prefs, setPrefs] = useState(getReaderPrefs);
  // Read before anything below overwrites the saved position for this chapter.
  const [initialProgress] = useState(() => getReadingProgress(novel));
  const [detail, setDetail] = useState<ChapterDetail | null>(null);
  const [loadError, setLoadError] = useState("");
  const [loadAttempt, setLoadAttempt] = useState(0);
  const articleRef = useRef<HTMLElement>(null);
  const progressBarRef = useRef<HTMLDivElement>(null);
  const restored = useRef(false);

  const updatePrefs = useCallback((patch: Partial<ReaderPrefs>) => {
    setPrefs((current) => {
      const nextPrefs = { ...current, ...patch };
      saveReaderPrefs(nextPrefs);
      return nextPrefs;
    });
  }, []);

  useEffect(() => {
    let active = true;
    loadChapter(novel, chapter)
      .then((loaded) => {
        if (!active) return;
        setDetail(loaded);
        setLoadError("");
      })
      .catch((caught) => {
        if (active) setLoadError(errorMessage(caught));
      });
    return () => { active = false; };
    // Sizes change when a translation lands, which reloads the text in place.
  }, [chapter, loadAttempt, novel]);

  useEffect(() => {
    if (detail && next) loadChapter(novel, next).catch(() => undefined);
  }, [detail, next, novel]);

  useLayoutEffect(() => {
    window.scrollTo(0, 0);
  }, []);

  // Restore the saved position once the text is on screen.
  useLayoutEffect(() => {
    if (!detail || restored.current) return;
    restored.current = true;
    const article = articleRef.current;
    if (initialProgress?.chapter === chapter.filename && initialProgress.scrollTop > 0 && article) {
      window.scrollTo(0, article.getBoundingClientRect().top + window.scrollY + initialProgress.scrollTop);
    } else {
      saveReadingProgress(novel, { chapter: chapter.filename, scrollTop: 0 });
    }
  }, [chapter.filename, detail, initialProgress, novel]);

  useEffect(() => {
    let timer = 0;
    let frame = 0;
    const onScroll = () => {
      if (!frame) {
        frame = requestAnimationFrame(() => {
          frame = 0;
          const bar = progressBarRef.current;
          const scrollable = document.documentElement.scrollHeight - window.innerHeight;
          if (bar) bar.style.width = `${scrollable > 0 ? Math.min(100, (window.scrollY / scrollable) * 100) : 0}%`;
        });
      }
      if (!restored.current || timer) return;
      timer = window.setTimeout(() => {
        timer = 0;
        const article = articleRef.current;
        if (!article) return;
        const articleTop = article.getBoundingClientRect().top + window.scrollY;
        saveReadingProgress(novel, { chapter: chapter.filename, scrollTop: Math.max(0, window.scrollY - articleTop) });
      }, 300);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.clearTimeout(timer);
      cancelAnimationFrame(frame);
    };
  }, [chapter.filename, novel]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable=true], [role=dialog]")) return;
      if (event.key === "ArrowLeft" && previous) navigate(readPath(novel, previous.filename));
      if (event.key === "ArrowRight" && next) navigate(readPath(novel, next.filename));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate, next, novel, previous]);

  const hasTranslation = Boolean(detail?.translated_exists && detail.translated.trim());
  const showRaw = prefs.showRaw || !hasTranslation;
  const text = detail ? (showRaw ? detail.source : detail.translated) : "";
  const [heading, ...paragraphs] = useMemo(() => splitParagraphs(text), [text]);
  const item = itemByFile.get(chapter.filename);
  const bookTitle = displayTitle(metadata, novel);
  const queued = item?.status === "pending" || item?.status === "translating";

  async function deleteChapter() {
    if (!window.confirm(`Delete "${chapter.title}"? The downloaded text and any translation will be removed.`)) return;
    const target = next || previous;
    if (await deleteChapters([chapter.filename])) {
      navigate(target ? readPath(novel, target.filename) : bookPath(novel), { replace: true });
    }
  }

  return (
    <div className="min-h-dvh">
      <header className="sticky top-0 z-30 border-b bg-background/85 backdrop-blur-md">
        <div className="mx-auto flex h-12 max-w-5xl items-center gap-0.5 px-2 sm:px-4">
          <IconButton className="md:hidden" label="Open menu" onClick={openNav}>
            <Menu />
          </IconButton>
          <Button asChild variant="ghost" size="icon" title="Back to book">
            <Link to={bookPath(novel)} aria-label="Back to book">
              <ArrowLeft />
            </Link>
          </Button>
          <div className="min-w-0 flex-1 px-1.5">
            <div className="truncate text-[11px] leading-tight text-muted-foreground">{bookTitle}</div>
            <div className="truncate text-sm font-medium leading-tight">{chapter.title.replace(/^\d+\s+/, "")}</div>
          </div>
          {hasTranslation && (
            <Segmented
              className="mr-1 hidden sm:flex"
              value={prefs.showRaw ? "raw" : "translated"}
              options={[
                { value: "raw", label: "Raw" },
                { value: "translated", label: "English" },
              ]}
              onChange={(value) => updatePrefs({ showRaw: value === "raw" })}
            />
          )}
          <ContentsSheet chapters={chapters} current={chapter.filename} novel={novel} />
          <ReaderSettings prefs={prefs} hasTranslation={hasTranslation} onChange={updatePrefs} />
        </div>
        <div className="h-0.5">
          <div ref={progressBarRef} className="h-full w-0 bg-foreground/30" />
        </div>
      </header>

      <article ref={articleRef} className="mx-auto px-5 pb-20 pt-8 sm:px-8 sm:pt-12" style={{ maxWidth: WIDTHS[prefs.width] }}>
        {detail && !hasTranslation && (
          <UntranslatedNotice
            status={item?.status}
            message={item?.message}
            busy={busy}
            onTranslate={(mode) => runTranslate(mode, [chapter.filename])}
          />
        )}
        {loadError ? (
          <div className="grid justify-items-center gap-3 py-20 text-center text-sm">
            <p className="text-destructive">{loadError}</p>
            <Button type="button" variant="outline" onClick={() => setLoadAttempt((attempt) => attempt + 1)}>Retry loading</Button>
          </div>
        ) : !detail ? (
          <ReaderSkeleton />
        ) : (
          <div
            className={cn(prefs.font === "serif" ? "font-serif" : "font-sans", "text-foreground/90 [&>p]:mb-[1.05em]")}
            style={{ fontSize: `${prefs.size}px`, lineHeight: LEADING[prefs.spacing] }}
            lang={showRaw ? "zh" : "en"}
          >
            <h1 className="mb-[1.4em] text-[1.45em] font-semibold leading-snug text-foreground">{heading || chapter.title}</h1>
            {paragraphs.map((paragraph, paragraphIndex) => (
              <p key={paragraphIndex}>{paragraph}</p>
            ))}
          </div>
        )}

        <nav className="mt-14 grid grid-cols-2 gap-3" aria-label="Chapter navigation">
          <ChapterLink chapter={previous} novel={novel} direction="previous" />
          <ChapterLink chapter={next} novel={novel} direction="next" />
        </nav>
        <p className="mt-4 text-center text-xs text-muted-foreground">
          Chapter {index + 1} of {chapters.length} · Use ← → to turn chapters
        </p>
        {!queued && (
          <div className="mt-8 flex justify-center">
            <Button type="button" variant="ghost" size="sm" className="text-muted-foreground hover:text-destructive" onClick={deleteChapter}>
              <Trash2 />
              Delete this chapter
            </Button>
          </div>
        )}
      </article>
    </div>
  );
}

function UntranslatedNotice({
  status,
  message,
  busy,
  onTranslate,
}: {
  status?: string;
  message?: string;
  busy: boolean;
  onTranslate: (mode: "full" | "only") => void;
}) {
  const working = status === "pending" || status === "translating";
  return (
    <div className="mb-10 flex flex-wrap items-center gap-3 rounded-xl border bg-card px-4 py-3 text-sm">
      {working ? <Loader2 className="size-4 animate-spin text-muted-foreground" /> : <WandSparkles className="size-4 text-muted-foreground" />}
      <div className="min-w-0 flex-1">
        <p>{working ? (status === "pending" ? "Queued for translation…" : "Translating this chapter…") : "Not translated yet. Showing the original."}</p>
        {status === "failed" && message && <p className="mt-0.5 text-xs text-destructive">{message}</p>}
      </div>
      {!working && (
        <div className="flex gap-2">
          <Button type="button" variant="outline" disabled={busy} onClick={() => onTranslate("only")}>Translate</Button>
          <Button type="button" disabled={busy} onClick={() => onTranslate("full")}>
            <WandSparkles />
            Translate + Glossary
          </Button>
        </div>
      )}
    </div>
  );
}

function ChapterLink({ chapter, novel, direction }: { chapter?: Chapter; novel: string; direction: "previous" | "next" }) {
  const isNext = direction === "next";
  if (!chapter) return <div />;
  return (
    <Link
      to={readPath(novel, chapter.filename)}
      className={cn("group grid min-w-0 gap-0.5 rounded-xl border bg-card px-4 py-3 transition-colors hover:bg-accent", isNext && "text-right")}
    >
      <span className={cn("flex items-center gap-1 text-xs text-muted-foreground", isNext && "justify-end")}>
        {!isNext && <ChevronLeft className="size-3.5" />}
        {isNext ? "Next" : "Previous"}
        {isNext && <ChevronRight className="size-3.5" />}
      </span>
      <span className="truncate text-sm font-medium">{chapter.title.replace(/^\d+\s+/, "")}</span>
    </Link>
  );
}

function ReaderSkeleton() {
  return (
    <div className="grid animate-pulse gap-4 pt-2" aria-label="Loading chapter">
      <div className="mb-6 h-7 w-2/3 rounded bg-muted" />
      {Array.from({ length: 9 }, (_, line) => (
        <div key={line} className="h-4 rounded bg-muted" style={{ width: `${70 + ((line * 37) % 30)}%` }} />
      ))}
    </div>
  );
}

function IconButton({ label, className, onClick, children }: { label: string; className?: string; onClick?: () => void; children: ReactNode }) {
  return (
    <Button type="button" variant="ghost" size="icon" className={className} onClick={onClick} aria-label={label} title={label}>
      {children}
    </Button>
  );
}

function Segmented<T extends string>({
  value,
  options,
  onChange,
  className,
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
  className?: string;
}) {
  return (
    <div className={cn("flex rounded-lg bg-muted p-0.5", className)} role="group">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "h-7 flex-1 rounded-md px-2.5 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground",
            value === option.value && "bg-card text-foreground shadow-sm"
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

function ReaderSettings({
  prefs,
  hasTranslation,
  onChange,
}: {
  prefs: ReaderPrefs;
  hasTranslation: boolean;
  onChange: (patch: Partial<ReaderPrefs>) => void;
}) {
  return (
    <Popover.Root>
      <Popover.Trigger asChild>
        <Button type="button" variant="ghost" size="icon" aria-label="Reading settings" title="Reading settings">
          <Type />
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          align="end"
          sideOffset={8}
          className="z-50 grid w-72 gap-3.5 rounded-xl border bg-popover p-3.5 text-popover-foreground shadow-xl data-[state=open]:animate-in data-[state=open]:fade-in data-[state=open]:zoom-in-95"
        >
          {hasTranslation && (
            <SettingRow label="Text">
              <Segmented
                value={prefs.showRaw ? "raw" : "translated"}
                options={[
                  { value: "raw", label: "Raw" },
                  { value: "translated", label: "English" },
                ]}
                onChange={(value) => onChange({ showRaw: value === "raw" })}
              />
            </SettingRow>
          )}
          <SettingRow label="Font">
            <Segmented
              value={prefs.font}
              options={[
                { value: "serif", label: "Serif" },
                { value: "sans", label: "Sans" },
              ]}
              onChange={(font) => onChange({ font })}
            />
          </SettingRow>
          <SettingRow label="Size">
            <div className="flex items-center justify-between rounded-lg bg-muted p-0.5">
              <button type="button" className="grid size-7 place-items-center rounded-md hover:bg-card" aria-label="Smaller text" onClick={() => onChange({ size: Math.max(13, prefs.size - 1) })}>
                <Minus className="size-3.5" />
              </button>
              <span className="text-xs tabular-nums">{prefs.size}px</span>
              <button type="button" className="grid size-7 place-items-center rounded-md hover:bg-card" aria-label="Larger text" onClick={() => onChange({ size: Math.min(30, prefs.size + 1) })}>
                <Plus className="size-3.5" />
              </button>
            </div>
          </SettingRow>
          <SettingRow label="Width">
            <Segmented
              value={prefs.width}
              options={[
                { value: "narrow", label: "Narrow" },
                { value: "comfort", label: "Comfort" },
                { value: "wide", label: "Wide" },
              ]}
              onChange={(width) => onChange({ width })}
            />
          </SettingRow>
          <SettingRow label="Spacing">
            <Segmented
              value={prefs.spacing}
              options={[
                { value: "compact", label: "Compact" },
                { value: "normal", label: "Normal" },
                { value: "relaxed", label: "Relaxed" },
              ]}
              onChange={(spacing) => onChange({ spacing })}
            />
          </SettingRow>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

function SettingRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid gap-1.5">
      <span className="text-xs font-medium text-muted-foreground">{label}</span>
      {children}
    </div>
  );
}

function ContentsSheet({ chapters, current, novel }: { chapters: Chapter[]; current: string; novel: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger asChild>
        <Button type="button" variant="ghost" size="icon" aria-label="Contents" title="Contents">
          <List />
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/40 data-[state=open]:animate-in data-[state=open]:fade-in" />
        <Dialog.Content
          aria-describedby={undefined}
          onOpenAutoFocus={(event) => event.preventDefault()}
          className="fixed inset-y-0 right-0 z-50 flex w-full max-w-sm flex-col border-l bg-popover text-popover-foreground shadow-2xl data-[state=open]:animate-in data-[state=open]:slide-in-from-right"
        >
          <div className="flex h-12 items-center gap-2 border-b px-4">
            <Dialog.Title className="flex-1 text-sm font-medium">Contents</Dialog.Title>
            <Dialog.Close asChild>
              <Button type="button" variant="ghost" size="icon-sm" aria-label="Close">
                <X />
              </Button>
            </Dialog.Close>
          </div>
          <ContentsList chapters={chapters} current={current} novel={novel} onPick={() => setOpen(false)} />
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

const ContentsList = memo(function ContentsList({
  chapters,
  current,
  novel,
  onPick,
}: {
  chapters: Chapter[];
  current: string;
  novel: string;
  onPick: () => void;
}) {
  const [query, setQuery] = useState("");
  const deferredQuery = useDeferredValue(query);
  const listRef = useRef<HTMLDivElement>(null);
  const visible = useMemo(() => {
    const normalized = deferredQuery.trim().toLocaleLowerCase();
    return normalized ? chapters.filter((chapter) => chapter.title.toLocaleLowerCase().includes(normalized)) : chapters;
  }, [chapters, deferredQuery]);

  useEffect(() => {
    listRef.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "center" });
  }, []);

  return (
    <>
      <div className="relative border-b p-2">
        <Search className="pointer-events-none absolute left-5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <input
          type="search"
          value={query}
          placeholder="Search chapters"
          aria-label="Search chapters"
          className="h-9 w-full rounded-lg bg-muted/60 pl-9 pr-3 text-sm outline-none placeholder:text-muted-foreground"
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>
      <div ref={listRef} className="scrollbar-thin min-h-0 flex-1 overflow-y-auto p-1.5">
        {visible.map((chapter) => (
          <Link
            key={chapter.filename}
            to={readPath(novel, chapter.filename)}
            onClick={onPick}
            aria-current={chapter.filename === current ? "page" : undefined}
            className={cn(
              "lazy-row [contain-intrinsic-size:auto_1.25rem] flex items-center gap-3 rounded-lg px-2.5 py-2 text-sm hover:bg-accent",
              chapter.filename === current && "bg-accent font-medium"
            )}
          >
            <span className="w-8 shrink-0 text-xs tabular-nums text-muted-foreground">{chapterNumber(chapter.filename) || ""}</span>
            <span className={cn("min-w-0 flex-1 truncate", !chapter.translated && "text-muted-foreground")}>
              {chapter.title.replace(/^\d+\s+/, "")}
            </span>
            {chapter.translated && <span className="size-1.5 shrink-0 rounded-full bg-success" aria-label="Translated" />}
          </Link>
        ))}
      </div>
    </>
  );
});
