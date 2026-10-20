import { lazy, Suspense, useCallback } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { BookOpen, Download, Library, Trash2 } from "lucide-react";
import { BookCover } from "@/components/BookCover";
import { EmptyState, Page, PageSpinner, ProgressBar } from "@/components/Page";
import { Button } from "@/components/ui/button";
import {
  bookPath,
  chapterNumber,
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
            <Button asChild variant="outline">
              <Link to="/books">Back to library</Link>
            </Button>
          }
        />
      </Page>
    );
  }

  return (
    <Page className="grid gap-6">
      <BookHero />
      <nav className="-mb-2 flex gap-1 border-b" aria-label="Book sections">
        {TABS.map((item) => {
          const count =
            item.value === "chapters" ? book.chapters.length : item.value === "glossary" ? book.glossary.length : null;
          return (
            <Link
              key={item.value}
              to={bookPath(book.novel, item.value)}
              replace
              aria-current={tab === item.value ? "page" : undefined}
              className={cn(
                "relative -mb-px flex items-center gap-2 border-b-2 border-transparent px-3 pb-3 pt-1 text-sm text-muted-foreground transition-colors hover:text-foreground",
                tab === item.value && "border-foreground text-foreground"
              )}
            >
              {item.label}
              {count ? <span className="text-xs tabular-nums text-muted-foreground">{formatInteger(count)}</span> : null}
            </Link>
          );
        })}
      </nav>
      {tab === "chapters" ? <ChaptersTab /> : tab === "sources" ? <SourcesTab /> : <GlossaryTab />}
    </Page>
  );
}

function BookHero() {
  const { novel, metadata, chapters, chaptersLoaded, translatedCount, exportEpub } = useBook();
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
          <div className="mt-auto flex flex-wrap gap-2 pt-5">
            <Button asChild size="lg" className={cn(!firstChapter && "pointer-events-none opacity-50")}>
              <Link to={readPath(novel, (resumeChapter || firstChapter)?.filename)} aria-disabled={!firstChapter}>
                <BookOpen />
                {resumeChapter ? `Continue · Ch. ${chapterNumber(resumeChapter.filename) || ""}` : "Start reading"}
              </Link>
            </Button>
            <Button type="button" variant="outline" size="lg" disabled={!canExport} onClick={exportEpub}>
              <Download />
              Export EPUB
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
