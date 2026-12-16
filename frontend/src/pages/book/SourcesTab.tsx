import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { ArrowRight, Download, ExternalLink, Languages, Link2, Loader2, Replace } from "lucide-react";
import { api } from "@/api";
import { Card } from "@/components/Page";
import { QidianLoginPanel } from "@/components/QidianLoginPanel";
import { ScrapeProgress } from "@/components/ScrapeProgress";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SUPPORTED_SITES, errorMessage, formatInteger, isSupportedSource, sourceHost } from "@/appUtils";
import { cn } from "@/lib/utils";
import { useBook } from "@/state/book";
import { useLibraryContext } from "@/state/library";
import { useStatus } from "@/state/status";
import type { DownloadTranslateMode, SourceEntry } from "@/types";

const DOWNLOAD_BATCH = 30;

function toInt(value: string) {
  const number = Number(value);
  return Number.isInteger(number) ? number : NaN;
}

function offsetLabel(offset: number) {
  if (offset === 0) return "Same chapter numbers as the book";
  return `Book chapter = source chapter ${offset > 0 ? "+" : "−"} ${Math.abs(offset)}`;
}

export function SourcesTab() {
  const { novel, metadata } = useBook();
  const library = useLibraryContext();
  const showStatus = useStatus();
  const lastChapter = metadata?.last_chapter_number ?? 0;
  const offset = metadata?.chapter_offset ?? 0;
  const sourceUrl = metadata?.source_url || "";
  const scrapeForThisBook = library.scrapeState.novel === novel;
  const downloading = library.scrapeState.running;
  // The button that started this book's running download shows the spinner.
  const runningMode = downloading && scrapeForThisBook ? (library.scrapeState.translate_mode ?? "") : null;

  const [from, setFrom] = useState(String(lastChapter + 1));
  const [to, setTo] = useState(String(lastChapter + DOWNLOAD_BATCH));
  const [changing, setChanging] = useState(false);
  const [newUrl, setNewUrl] = useState("");
  const [bookStart, setBookStart] = useState(String(lastChapter + 1));
  const [sourceStart, setSourceStart] = useState(String(lastChapter + 1));
  const [saving, setSaving] = useState(false);

  // Follow the book as chapters arrive so the next batch is pre-filled.
  useEffect(() => {
    setFrom(String(lastChapter + 1));
    setTo(String(lastChapter + DOWNLOAD_BATCH));
    setBookStart(String(lastChapter + 1));
    setSourceStart(String(lastChapter + 1));
  }, [lastChapter]);

  const fromNumber = toInt(from);
  const toNumber = toInt(to);
  const rangeValid = fromNumber >= 1 && toNumber >= fromNumber && fromNumber - offset >= 1;

  async function download(translateMode: DownloadTranslateMode, event?: FormEvent) {
    event?.preventDefault();
    if (!sourceUrl || !rangeValid) return;
    await library.runScrape({
      url: sourceUrl,
      start: fromNumber - offset,
      end: toNumber - offset,
      novel,
      chapter_offset: offset,
      translate_mode: translateMode,
    });
  }

  const bookStartNumber = toInt(bookStart);
  const sourceStartNumber = toInt(sourceStart);
  const newOffset = bookStartNumber - sourceStartNumber;
  const newUrlTrimmed = newUrl.trim();
  const switchValid =
    isSupportedSource(newUrlTrimmed) && bookStartNumber >= 1 && sourceStartNumber >= 1 && Number.isFinite(newOffset);

  async function saveSource(thenDownload: boolean) {
    if (!switchValid) return;
    setSaving(true);
    try {
      await api.setNovelSource({ novel, url: newUrlTrimmed, chapter_offset: newOffset, since_chapter: bookStartNumber });
      await library.loadMetadata(novel);
      setChanging(false);
      setNewUrl("");
      showStatus(`Source changed to ${sourceHost(newUrlTrimmed)}.`);
      if (thenDownload) {
        await library.runScrape({
          url: newUrlTrimmed,
          start: sourceStartNumber,
          end: sourceStartNumber + DOWNLOAD_BATCH - 1,
          novel,
          chapter_offset: newOffset,
        });
      }
    } catch (caught) {
      showStatus(errorMessage(caught), true);
    } finally {
      setSaving(false);
    }
  }

  const history = [...(metadata?.sources || [])].reverse();

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <div className="grid content-start gap-4">
        <p className="text-sm text-muted-foreground">
          Where this book's chapters come from. Switch to another site at any point, and new chapters continue the same book.
        </p>

        <Card className="overflow-hidden">
          <div className="flex items-start gap-3 p-4">
            <div className="grid size-9 shrink-0 place-items-center rounded-lg border bg-muted/50 text-muted-foreground">
              <Link2 className="size-4" />
            </div>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{sourceUrl ? sourceHost(sourceUrl) : "No source link"}</span>
                {sourceUrl && <span className="rounded-full bg-success/15 px-2 py-0.5 text-[11px] font-medium text-success">Current</span>}
              </div>
              {sourceUrl ? (
                <a
                  href={sourceUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="mt-0.5 flex min-w-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                >
                  <span className="truncate">{sourceUrl}</span>
                  <ExternalLink className="size-3 shrink-0" />
                </a>
              ) : (
                <p className="mt-0.5 text-xs text-muted-foreground">Add a source link to download more chapters.</p>
              )}
              {sourceUrl && <p className="mt-1 text-xs text-muted-foreground">{offsetLabel(offset)}</p>}
            </div>
            {!changing && (
              <Button type="button" variant="outline" onClick={() => setChanging(true)}>
                <Replace />
                {sourceUrl ? "Change source" : "Add source"}
              </Button>
            )}
          </div>

          {sourceUrl && !changing && (
            <form onSubmit={(event) => void download("", event)} className="flex flex-wrap items-end gap-3 border-t bg-muted/20 px-4 py-3">
              <Field label="Download chapters" htmlFor="download-from">
                <div className="flex items-center gap-2">
                  <Input id="download-from" type="number" min={1} className="h-9 w-24 bg-card" value={from} onChange={(event) => setFrom(event.target.value)} />
                  <span className="text-muted-foreground">to</span>
                  <Input aria-label="Last chapter" type="number" min={1} className="h-9 w-24 bg-card" value={to} onChange={(event) => setTo(event.target.value)} />
                </div>
              </Field>
              <Button type="submit" variant="outline" size="lg" className="bg-card" disabled={!rangeValid || downloading}>
                {runningMode === "" ? <Loader2 className="animate-spin" /> : <Download />}
                Download
              </Button>
              <Button type="button" size="lg" disabled={!rangeValid || downloading} onClick={() => void download("full")}>
                {runningMode === "full" ? <Loader2 className="animate-spin" /> : <Languages />}
                Download & translate
              </Button>
              <p className="basis-full text-xs text-muted-foreground">
                The book has chapters up to {formatInteger(lastChapter)}.
                {offset !== 0 && rangeValid && ` Fetches source chapters ${fromNumber - offset}–${toNumber - offset}.`}
              </p>
            </form>
          )}

          {changing && (
            <ChangeSourceForm
              url={newUrl}
              bookStart={bookStart}
              sourceStart={sourceStart}
              offset={newOffset}
              valid={switchValid}
              saving={saving || downloading}
              onUrlChange={setNewUrl}
              onBookStartChange={setBookStart}
              onSourceStartChange={setSourceStart}
              onCancel={() => setChanging(false)}
              onSave={saveSource}
            />
          )}
        </Card>

        {(sourceHost(changing ? newUrlTrimmed : sourceUrl) === "qidian.com") && (
          <QidianLoginPanel auth={library.qidianAuth} onSaveCookies={library.saveQidianCookies} onLogout={library.logoutQidian} />
        )}
        {scrapeForThisBook && <ScrapeProgress state={library.scrapeState} onCancel={library.cancelScrape} />}
      </div>

      <aside className="grid content-start gap-2">
        <h2 className="text-sm font-medium">History</h2>
        {history.length === 0 ? (
          <p className="text-sm text-muted-foreground">No sources recorded yet.</p>
        ) : (
          <ol className="grid gap-2">
            {history.map((entry, index) => (
              <HistoryItem key={`${entry.url}-${index}`} entry={entry} current={index === 0} />
            ))}
          </ol>
        )}
      </aside>
    </div>
  );
}

function ChangeSourceForm({
  url,
  bookStart,
  sourceStart,
  offset,
  valid,
  saving,
  onUrlChange,
  onBookStartChange,
  onSourceStartChange,
  onCancel,
  onSave,
}: {
  url: string;
  bookStart: string;
  sourceStart: string;
  offset: number;
  valid: boolean;
  saving: boolean;
  onUrlChange: (value: string) => void;
  onBookStartChange: (value: string) => void;
  onSourceStartChange: (value: string) => void;
  onCancel: () => void;
  onSave: (thenDownload: boolean) => void;
}) {
  const trimmed = url.trim();
  const sourceNumber = toInt(sourceStart);
  const bookNumber = toInt(bookStart);
  return (
    <form
      className="grid gap-4 border-t bg-muted/20 p-4"
      onSubmit={(event) => {
        event.preventDefault();
        onSave(true);
      }}
    >
      <Field label="New source URL" htmlFor="new-source-url">
        <Input
          id="new-source-url"
          type="url"
          className="h-9 bg-card"
          placeholder="https://www.69shuba.com/book/12345.htm"
          value={url}
          autoFocus
          onChange={(event) => onUrlChange(event.target.value)}
        />
        <span className={cn("text-xs text-muted-foreground", trimmed && !isSupportedSource(trimmed) && "text-destructive")}>
          {trimmed && !isSupportedSource(trimmed) ? "Unsupported site. " : ""}Book page on {SUPPORTED_SITES.join(", ")}.
        </span>
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Continue the book at chapter" htmlFor="switch-book-start">
          <Input id="switch-book-start" type="number" min={1} className="h-9 bg-card" value={bookStart} onChange={(event) => onBookStartChange(event.target.value)} />
        </Field>
        <Field label="…which is this chapter on the new site" htmlFor="switch-source-start">
          <Input id="switch-source-start" type="number" min={1} className="h-9 bg-card" value={sourceStart} onChange={(event) => onSourceStartChange(event.target.value)} />
        </Field>
      </div>
      {Number.isFinite(offset) && sourceNumber >= 1 && bookNumber >= 1 && (
        <p className="rounded-lg border bg-card px-3 py-2 text-xs text-muted-foreground">
          Source chapter <span className="font-medium text-foreground">{sourceNumber}</span> is saved as book chapter{" "}
          <span className="font-medium text-foreground">{bookNumber}</span>, {sourceNumber + 1} as {bookNumber + 1}, and so on.{" "}
          {offset !== 0 && "Numbering differs between sites, so check the chapter title on the new site."}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="lg" disabled={!valid || saving}>
          {saving ? <Loader2 className="animate-spin" /> : <ArrowRight />}
          Save & download {DOWNLOAD_BATCH}
        </Button>
        <Button type="button" variant="outline" size="lg" disabled={!valid || saving} onClick={() => onSave(false)}>
          Save source only
        </Button>
        <Button type="button" variant="ghost" size="lg" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function Field({ label, htmlFor, children }: { label: string; htmlFor: string; children: ReactNode }) {
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={htmlFor} className="text-xs font-medium text-muted-foreground">{label}</Label>
      {children}
    </div>
  );
}

function HistoryItem({ entry, current }: { entry: SourceEntry; current: boolean }) {
  return (
    <li className={cn("grid gap-0.5 rounded-lg border bg-card px-3 py-2.5 text-xs", !current && "opacity-75")}>
      <div className="flex items-center gap-2">
        <span className="truncate text-sm font-medium">{sourceHost(entry.url) || entry.url}</span>
        {current && <span className="ml-auto shrink-0 text-[11px] text-success">Current</span>}
      </div>
      <a href={entry.url} target="_blank" rel="noopener noreferrer" className="truncate text-muted-foreground hover:text-foreground">
        {entry.url}
      </a>
      <span className="text-muted-foreground">
        {[
          entry.since_chapter ? `From chapter ${formatInteger(entry.since_chapter)}` : "",
          entry.chapter_offset ? offsetLabel(entry.chapter_offset) : "",
          entry.added_at ? new Date(entry.added_at * 1000).toLocaleDateString() : "",
        ].filter(Boolean).join(" · ")}
      </span>
    </li>
  );
}
