import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { BookOpen, Download, Library, Loader2, Trash2 } from "lucide-react";
import { BookCover } from "@/components/BookCover";
import { EmptyState, Page, PageSpinner, ProgressBar } from "@/components/Page";
import { Button } from "@/components/ui/button";
import {
  bookPath,
  chapterNumber,
  displayDescription,
  displayTitle,
  formatInteger,
  getReadingProgress,
  readPath,
  sourceHost,
  type BookTab,
} from "@/appUtils";
import { cn } from "@/lib/utils";
import { ChaptersTab } from "@/pages/book/ChaptersTab";
import { SourcesTab } from "@/pages/book/SourcesTab";
import { BookToolbarSlot } from "@/pages/book/toolbarSlot";
import { useBook } from "@/state/book";
import { useLibraryContext } from "@/state/library";
import type { GlossaryEntry } from "@/types";

const GlossaryPage = lazy(() => import("@/pages/GlossaryPage").then((module) => ({ default: module.GlossaryPage })));

const TABS: { value: BookTab; label: string }[] = [
  { value: "chapters", label: "Chapters" },
  { value: "sources", label: "Sources" },
  { value: "glossary", label: "Glossary" },
];

export function BookPage() {
  const [searchParams] = useSearchParams();
  const routeBook = searchParams.get("book") || "";
  const requestedTab = searchParams.get("tab");
  const tab: BookTab = requestedTab === "sources" || requestedTab === "glossary" ? requestedTab : "chapters";
  const book = useBook();

  if (!routeBook) return <Navigate to="/books" replace />;
  // The shell switches the current book from the URL; wait for it to catch up.
  if (book.novel !== routeBook) return <PageSpinner />;
  if (book.loadError) {
    return (
      <Page>
        <EmptyState
          icon={<Library />}
          title="This book could not be opened"
          description={book.loadError}
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <Button type="button" onClick={book.retryLoad}>Retry loading</Button>
              <Button asChild variant="outline">
                <Link to="/books">Back to library</Link>
              </Button>
            </div>
          }
        />
      </Page>
    );
  }

  return (
    <Page className="grid gap-6">
      <BookHero />
      <BookSections tab={tab} />
    </Page>
  );
}

// Matches the mobile top bar (h-12) the sticky header sits under below md.
const MOBILE_TOP_BAR = 48;

/** True once the element right above the sticky header has scrolled under it. */
function useStuck() {
  const sentinel = useRef<HTMLDivElement>(null);
  const [stuck, setStuck] = useState(false);
  useEffect(() => {
    const element = sentinel.current;
    if (!element) return;
    const desktop = window.matchMedia("(min-width: 768px)");
    let observer: IntersectionObserver | null = null;
    const observe = () => {
      observer?.disconnect();
      const top = desktop.matches ? 0 : MOBILE_TOP_BAR;
      observer = new IntersectionObserver(
        ([entry]) => setStuck(!entry.isIntersecting && entry.boundingClientRect.top <= top + 1),
        { rootMargin: `-${top + 1}px 0px 0px 0px` }
      );
      observer.observe(element);
    };
    observe();
    desktop.addEventListener("change", observe);
    return () => {
      observer?.disconnect();
      desktop.removeEventListener("change", observe);
    };
  }, []);
  return { sentinel, stuck };
}

function BookSections({ tab }: { tab: BookTab }) {
  const { novel, metadata, chapters, glossary } = useBook();
  const { sentinel, stuck } = useStuck();
  const [toolbarSlot, setToolbarSlot] = useState<HTMLDivElement | null>(null);
  const title = displayTitle(metadata, novel);

  return (
    <div>
      <div ref={sentinel} aria-hidden className="h-px" />
      <div
        className={cn(
          "sticky top-12 z-20 -mx-4 bg-background/90 px-4 backdrop-blur-md transition-shadow sm:-mx-8 sm:px-8 md:top-0",
          stuck && "shadow-[0_10px_20px_-18px_rgba(0,0,0,0.6)]"
        )}
      >
        <div className="flex h-12 items-stretch gap-4 border-b">
          {stuck && (
            <button
              type="button"
              onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
              className="hidden min-w-0 max-w-72 shrink items-center gap-2.5 duration-200 animate-in fade-in slide-in-from-left-2 md:flex"
              title="Back to top"
            >
              <BookCover url={metadata?.cover_url} title={title} className="h-7 w-5 shrink-0 rounded-[3px]" iconClassName="size-3" />
              <span className="truncate text-sm font-medium">{title}</span>
            </button>
          )}
          <nav className="flex min-w-0 items-stretch gap-1" aria-label="Book sections">
            {TABS.map((item) => {
              const count = item.value === "chapters" ? chapters.length : item.value === "glossary" ? glossary.length : null;
              return (
                <Link
                  key={item.value}
                  to={bookPath(novel, item.value)}
                  replace
                  aria-current={tab === item.value ? "page" : undefined}
                  className={cn(
                    "relative -mb-px flex shrink-0 items-center gap-2 border-b-2 border-transparent px-3 text-sm text-muted-foreground transition-colors hover:text-foreground",
                    tab === item.value && "border-foreground text-foreground"
                  )}
                >
                  {item.label}
                  {count ? <span className="text-xs tabular-nums text-muted-foreground">{formatInteger(count)}</span> : null}
                </Link>
              );
            })}
          </nav>
        </div>
        <div ref={setToolbarSlot} />
      </div>
      <BookToolbarSlot.Provider value={toolbarSlot}>
        {/* The chapters toolbar in the sticky header already pads its bottom. */}
        <div className={tab === "chapters" ? "pt-1" : "pt-5"}>
          {tab === "chapters" ? <ChaptersTab /> : tab === "sources" ? <SourcesTab /> : <GlossaryTab />}
        </div>
      </BookToolbarSlot.Provider>
    </div>
  );
}

function BookHero() {
  const { novel, metadata, chapters, chaptersLoaded, translatedCount, exportEpub, exportProgress } = useBook();
  const { deleteBook } = useLibraryContext();
  const navigate = useNavigate();
  const title = displayTitle(metadata, novel);
  const progress = getReadingProgress(novel);
  const resumeChapter = chapters.find((chapter) => chapter.filename === progress?.chapter);
  const firstChapter = chapters[0];
  const canExport = chapters.length > 0 && translatedCount > 0;
  const host = sourceHost(metadata?.source_url);
  const total = chaptersLoaded ? chapters.length : metadata?.chapter_count || 0;
  const translated = chaptersLoaded ? translatedCount : metadata?.translated_count || 0;

  return (
    <section className="relative overflow-hidden rounded-xl border bg-card">
      {metadata?.cover_url && (
        <img
          src={metadata.cover_url}
          alt=""
          aria-hidden
          className="pointer-events-none absolute inset-y-0 right-0 hidden h-full w-3/5 object-cover opacity-20 blur-[1px] [mask-image:linear-gradient(to_right,transparent,black_70%)] sm:block"
        />
      )}
      <div className="relative flex gap-5 p-5 sm:gap-7 sm:p-6">
        <BookCover
          url={metadata?.cover_url}
          title={title}
          className="aspect-[2/3] w-24 shrink-0 self-start rounded-md shadow-lg ring-1 ring-black/10 sm:w-36"
          iconClassName="size-8"
        />
        <div className="flex min-w-0 flex-1 flex-col">
          {title !== novel && <div className="truncate text-sm text-muted-foreground">{novel}</div>}
          <h1 className="mt-0.5 text-xl font-bold leading-tight tracking-tight [overflow-wrap:anywhere] sm:text-3xl">{title}</h1>
          <div className="mt-1.5 text-sm text-muted-foreground">
            {[host, `${formatInteger(total)} chapters`, `${formatInteger(translated)} translated`].filter(Boolean).join(" · ")}
          </div>
          <ProgressBar className="mt-3 max-w-xs" value={total ? (translated / total) * 100 : 0} />
          <BookDescription text={displayDescription(metadata)} />
          <div className="mt-auto flex flex-wrap gap-2 pt-5">
            <Button asChild size="lg" className={cn(!firstChapter && "pointer-events-none opacity-50")}>
              <Link to={readPath(novel, (resumeChapter || firstChapter)?.filename)} aria-disabled={!firstChapter}>
                <BookOpen />
                {resumeChapter ? `Continue · Ch. ${chapterNumber(resumeChapter.filename) || ""}` : "Start reading"}
              </Link>
            </Button>
            <Button
              type="button"
              variant="outline"
              size="lg"
              disabled={!canExport || exportProgress !== null}
              onClick={exportEpub}
            >
              {exportProgress === null ? <Download /> : <Loader2 className="animate-spin" />}
              {exportProgress === null
                ? "Export EPUB"
                : Number.isNaN(exportProgress) || exportProgress === 0
                  ? "Exporting…"
                  : `Exporting… ${Math.round(exportProgress * 100)}%`}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon-lg"
              className="text-muted-foreground hover:text-destructive"
              title="Delete book"
              aria-label={`Delete ${title}`}
              onClick={async () => {
                if (await deleteBook(novel)) navigate("/books");
              }}
            >
              <Trash2 />
            </Button>
          </div>
        </div>
      </div>
    </section>
  );
}

/** The synopsis, cut to a few lines until the reader asks for the rest. */
function BookDescription({ text }: { text: string }) {
  const paragraph = useRef<HTMLParagraphElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [overflows, setOverflows] = useState(false);

  useLayoutEffect(() => {
    const element = paragraph.current;
    if (!element || expanded) return;
    const measure = () => setOverflows(element.scrollHeight > element.clientHeight + 1);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [expanded, text]);

  if (!text) return null;
  return (
    <div className="mt-4 max-w-2xl">
      <p
        ref={paragraph}
        className={cn(
          "whitespace-pre-line text-sm leading-relaxed text-muted-foreground [overflow-wrap:anywhere]",
          !expanded && "line-clamp-3"
        )}
      >
        {text}
      </p>
      {(overflows || expanded) && (
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          aria-expanded={expanded}
          className="mt-1 text-xs font-medium text-foreground/80 hover:text-foreground"
        >
          {expanded ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}

function GlossaryTab() {
  const { novel, glossary, setGlossary, saveGlossary } = useBook();
  const addEntry = useCallback(() => {
    setGlossary((current) => [...current, { source_term: "", english_term: "", category: "", gender_or_pronoun: "" }]);
  }, [setGlossary]);
  const updateEntry = useCallback(
    (index: number, patch: Partial<GlossaryEntry>) => {
      setGlossary((current) => current.map((entry, entryIndex) => (entryIndex === index ? { ...entry, ...patch } : entry)));
    },
    [setGlossary]
  );
  const removeEntry = useCallback(
    (index: number) => setGlossary((current) => current.filter((_, entryIndex) => entryIndex !== index)),
    [setGlossary]
  );
  return (
    <Suspense fallback={<PageSpinner />}>
      <GlossaryPage
        glossary={glossary}
        novel={novel}
        onAdd={addEntry}
        onRemove={removeEntry}
        onSave={saveGlossary}
        onUpdate={updateEntry}
      />
    </Suspense>
  );
}
