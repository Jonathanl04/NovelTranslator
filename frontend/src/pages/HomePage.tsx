import { useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { Download, Languages, Loader2 } from "lucide-react";
import { BookCover } from "@/components/BookCover";
import { Page, ProgressBar } from "@/components/Page";
import { QidianLoginPanel } from "@/components/QidianLoginPanel";
import { ScrapeProgress } from "@/components/ScrapeProgress";
import { Button } from "@/components/ui/button";
import {
  SUPPORTED_SITES,
  bookPath,
  chapterNumber,
  displayTitle,
  formatInteger,
  getReadingProgress,
  isSupportedSource,
  readPath,
  sourceHost,
  sourceKey,
} from "@/appUtils";
import { useLibraryContext } from "@/state/library";
import { useStatus } from "@/state/status";
import type { DownloadTranslateMode, NovelMetadata } from "@/types";

export function HomePage() {
  const library = useLibraryContext();
  const showStatus = useStatus();
  const [url, setUrl] = useState("");
  const [start, setStart] = useState("1");
  const [end, setEnd] = useState("30");
  const trimmedUrl = url.trim();
  const supported = isSupportedSource(trimmedUrl);
  const { running: busy, stage, result, novel } = library.scrapeState;
  const downloadedBook = result?.novel || novel;

  // A link that is already some book's source continues that book, offset included.
  const matchedBook = useMemo<NovelMetadata | undefined>(() => {
    if (!supported) return undefined;
    const key = sourceKey(trimmedUrl);
    return Object.values(library.metadataByName).find(
      (metadata) => metadata.source_url && sourceKey(metadata.source_url) === key
    );
  }, [library.metadataByName, supported, trimmedUrl]);

  const startNumber = Number(start);
  const endNumber = Number(end);
  const rangeValid = Number.isInteger(startNumber) && Number.isInteger(endNumber) && startNumber >= 1 && endNumber >= startNumber;
  const canSubmit = supported && rangeValid && !busy;

  function continueMatchedBook() {
    if (!matchedBook) return;
    const next = Math.max(1, matchedBook.last_chapter_number + 1 - matchedBook.chapter_offset);
    setStart(String(next));
    setEnd(String(next + 29));
  }

  async function submit(translateMode: DownloadTranslateMode, event?: FormEvent) {
    event?.preventDefault();
    if (!trimmedUrl) return;
    if (!supported) {
      showStatus(`Unsupported link. Use a book page from ${SUPPORTED_SITES.join(", ")}.`, true);
      return;
    }
    if (!rangeValid) {
      showStatus("Enter a valid chapter range.", true);
      return;
    }
    await library.runScrape({
      url: trimmedUrl,
      start: startNumber,
      end: endNumber,
      novel: matchedBook?.name,
      chapter_offset: matchedBook?.chapter_offset,
      translate_mode: translateMode,
    });
  }
  // The button that started the running download shows the spinner.
  const runningMode = busy ? (library.scrapeState.translate_mode ?? "") : null;

  return (
    <Page className="max-w-3xl pt-[12vh] sm:pt-[16vh]">
      <h1 className="px-1 text-xl font-semibold text-muted-foreground sm:text-2xl">
        Download into{" "}
        {matchedBook ? (
          <Link to={bookPath(matchedBook.name)} className="text-foreground underline decoration-dotted underline-offset-4">
            {displayTitle(matchedBook, matchedBook.name)}
          </Link>
        ) : (
          <span className="text-foreground underline decoration-dotted underline-offset-4">a new book</span>
        )}
      </h1>

      <form
        onSubmit={(event) => void submit("", event)}
        className="mt-3 rounded-2xl border bg-card shadow-sm transition-colors focus-within:border-ring/50"
      >
        <label htmlFor="scrape-url" className="sr-only">Source URL</label>
        <textarea
          id="scrape-url"
          value={url}
          rows={2}
          placeholder="Paste a book link from 52shuku, 69shuba, novel543, twkan, uukanshu, Bookto or Qidian…"
          className="block w-full resize-none bg-transparent px-5 pt-4 text-[15px] outline-none placeholder:text-muted-foreground"
          onChange={(event) => setUrl(event.target.value.replace(/\s*\n\s*/g, ""))}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              void submit("");
            }
          }}
        />
        <div className="flex flex-wrap items-center gap-2 px-3 pb-3 pt-1">
          <div className="flex items-center gap-1.5 rounded-lg px-2 text-sm text-muted-foreground">
            <span>Chapters</span>
            <RangeInput label="First chapter" value={start} onChange={setStart} />
            <span>–</span>
            <RangeInput label="Last chapter" value={end} onChange={setEnd} />
          </div>
          {trimmedUrl && !supported && (
            <span className="text-xs text-destructive">Unsupported site</span>
          )}
          <div className="ml-auto flex gap-2">
            <Button type="submit" variant="outline" className="rounded-full" disabled={!canSubmit}>
              {runningMode === "" ? <Loader2 className="animate-spin" /> : <Download />}
              Download
            </Button>
            <Button type="button" className="rounded-full" disabled={!canSubmit} onClick={() => void submit("full")}>
              {runningMode === "full" ? <Loader2 className="animate-spin" /> : <Languages />}
              Download & translate
            </Button>
          </div>
        </div>
      </form>

      <div className="mt-2.5 grid gap-2.5 px-1">
        {matchedBook ? (
          <p className="text-xs text-muted-foreground">
            This is the current source of this book
            {matchedBook.chapter_offset !== 0 &&
              ` (saved as book chapter = source chapter ${matchedBook.chapter_offset > 0 ? "+" : "−"} ${Math.abs(matchedBook.chapter_offset)})`}
            . It has {formatInteger(matchedBook.chapter_count)} chapters.{" "}
            <button type="button" className="font-medium text-foreground underline-offset-4 hover:underline" onClick={continueMatchedBook}>
              Get the next 30
            </button>
          </p>
        ) : (
          <p className="text-xs text-muted-foreground">Works with {SUPPORTED_SITES.join(" · ")}</p>
        )}
        {sourceHost(trimmedUrl) === "qidian.com" && (
          <QidianLoginPanel auth={library.qidianAuth} onSaveCookies={library.saveQidianCookies} onLogout={library.logoutQidian} />
        )}
        <ScrapeProgress state={library.scrapeState} onCancel={library.cancelScrape} />
        {!busy && (stage === "done" || stage === "cancelled") && downloadedBook && (
          <Link to={bookPath(downloadedBook)} className="text-sm font-medium hover:underline">
            Open {displayTitle(library.metadataByName[downloadedBook], downloadedBook)}
          </Link>
        )}
      </div>

      <ContinueReading />
    </Page>
  );
}

function RangeInput({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return (
    <input
      type="number"
      min={1}
      inputMode="numeric"
      aria-label={label}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      className="h-7 w-16 rounded-md border border-transparent bg-muted/60 px-2 text-center text-sm tabular-nums text-foreground outline-none focus:border-ring/50"
    />
  );
}

function ContinueReading() {
  const { recentBooks, metadataByName, novels } = useLibraryContext();
  const books = useMemo(() => {
    const recent = recentBooks.slice(0, 4);
    if (recent.length > 0) return recent;
    return [...novels]
      .sort((a, b) => (metadataByName[b]?.updated_at || 0) - (metadataByName[a]?.updated_at || 0))
      .slice(0, 4);
  }, [metadataByName, novels, recentBooks]);
  if (books.length === 0) return null;

  return (
    <section className="mt-12">
      <div className="mb-2.5 flex items-center justify-between px-1 text-sm">
        <h2 className="text-muted-foreground">{recentBooks.length > 0 ? "Continue reading" : "Recently updated"}</h2>
        <Link to="/books" className="text-muted-foreground hover:text-foreground">See all</Link>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        {books.map((name) => {
          const metadata = metadataByName[name];
          const title = displayTitle(metadata, name);
          const progress = getReadingProgress(name);
          const total = metadata?.chapter_count || 0;
          const translated = metadata?.translated_count || 0;
          return (
            <Link
              key={name}
              to={progress ? readPath(name, progress.chapter) : bookPath(name)}
              className="flex min-w-0 items-center gap-3 rounded-xl border bg-card p-2.5 text-left transition-colors hover:bg-accent"
            >
              <BookCover url={metadata?.cover_url} title={title} className="h-14 w-10 shrink-0 rounded" iconClassName="size-4" />
              <span className="grid min-w-0 flex-1 gap-1">
                <span className="truncate text-sm font-medium">{title}</span>
                <span className="truncate text-xs text-muted-foreground">
                  {progress ? `Chapter ${chapterNumber(progress.chapter) || "?"} · ` : ""}
                  {formatInteger(translated)}/{formatInteger(total)} translated
                </span>
                <ProgressBar value={total ? (translated / total) * 100 : 0} />
              </span>
            </Link>
          );
        })}
      </div>
    </section>
  );
}
