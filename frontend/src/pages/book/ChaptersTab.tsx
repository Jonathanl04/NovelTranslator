import { memo, useCallback, useContext, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { Ban, Check, CircleAlert, Clock, Hourglass, ListChecks, Loader2, Search, Trash2, WandSparkles } from "lucide-react";
import { EmptyState, PageSpinner } from "@/components/Page";
import { Button } from "@/components/ui/button";
import { chapterNumber, formatInteger, getReadingProgress, readPath } from "@/appUtils";
import { cn } from "@/lib/utils";
import { BookToolbarSlot } from "@/pages/book/toolbarSlot";
import { useBook } from "@/state/book";
import type { BulkItem, Chapter } from "@/types";

export function ChaptersTab() {
  const {
    novel, chapters, chaptersLoaded, translatedCount, bulk, busy, queueActive, counts, itemByFile, runTranslate,
    abortBulkTranslation, retryFailedChapters, deleteChapters,
  } = useBook();
  const navigate = useNavigate();
  const toolbarSlot = useContext(BookToolbarSlot);
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search);
  const { selection, setSelection } = bulk;
  const lastClicked = useRef<number | null>(null);
  const lastRead = getReadingProgress(novel)?.chapter;

  const visibleChapters = useMemo(() => {
    const query = deferredSearch.trim().toLocaleLowerCase();
    if (!query) return chapters;
    return chapters.filter((chapter) => `${chapter.title} ${chapter.filename}`.toLocaleLowerCase().includes(query));
  }, [chapters, deferredSearch]);

  const visibleRef = useRef(visibleChapters);
  visibleRef.current = visibleChapters;

  const toggle = useCallback(
    (index: number, checked: boolean, extendRange: boolean) => {
      const visible = visibleRef.current;
      const anchor = lastClicked.current;
      const [from, to] = extendRange && anchor !== null ? [Math.min(anchor, index), Math.max(anchor, index)] : [index, index];
      lastClicked.current = index;
      setSelection((current) => {
        const next = new Set(current);
        for (const chapter of visible.slice(from, to + 1)) {
          if (checked) next.add(chapter.filename);
          else next.delete(chapter.filename);
        }
        return next;
      });
    },
    [setSelection]
  );
  const open = useCallback((filename: string) => navigate(readPath(novel, filename)), [navigate, novel]);

  function selectUntranslated() {
    setSelection(new Set(chapters.filter((chapter) => !chapter.translated).map((chapter) => chapter.filename)));
  }
  function selectFromLastRead() {
    const startIndex = chapters.findIndex((chapter) => chapter.filename === lastRead);
    setSelection(new Set(chapters.slice(Math.max(0, startIndex)).filter((chapter) => !chapter.translated).map((chapter) => chapter.filename)));
  }
  function selectedFilenames() {
    return chapters.filter((chapter) => selection.has(chapter.filename)).map((chapter) => chapter.filename);
  }
  function onTranslate(mode: "full" | "only") {
    void runTranslate(mode, selectedFilenames());
  }
  function onDelete() {
    const filenames = selectedFilenames();
    const only = filenames.length === 1 ? chapters.find((chapter) => chapter.filename === filenames[0]) : undefined;
    const subject = only ? `"${only.title}"` : `${filenames.length} chapters`;
    if (!window.confirm(`Delete ${subject}? The downloaded text and any translation will be removed.`)) return;
    void deleteChapters(filenames);
  }

  if (!chaptersLoaded) return <PageSpinner />;
  if (chapters.length === 0) {
    return <EmptyState icon={<ListChecks />} title="No chapters yet" description="Download chapters from the Sources tab." />;
  }

  const chapterItems = bulk.items.filter((item) => item.mode !== "name");
  const finished = counts.done + counts.failed;
  const limitPaused = queueActive && counts.limited > 0 && bulk.limitResumeAt !== null;
  const selectedCount = selection.size;
  const canTranslate = !busy && selectedCount > 0;

  // Rendered into the book page's sticky header so the actions stay in reach
  // anywhere in a long list.
  const toolbar = (
    <div className="grid gap-2 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 basis-40">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <input
            type="search"
            value={search}
            placeholder="Search chapters"
            aria-label="Search chapters"
            className="h-9 w-full rounded-lg border bg-card pl-9 pr-3 text-sm outline-none placeholder:text-muted-foreground focus:border-ring/50"
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <div className="flex gap-2">
          {selectedCount > 0 && (
            <Button type="button" variant="destructive" size="lg" onClick={onDelete} disabled={busy} title="Delete selected chapters">
              <Trash2 />
              <span className="max-sm:sr-only">Delete</span>
            </Button>
          )}
          <Button type="button" variant="outline" size="lg" onClick={() => onTranslate("only")} disabled={!canTranslate} title="Translate with the current glossary">
            <Check />
            <span className="max-sm:sr-only">Translate Only</span>
          </Button>
          <Button type="button" size="lg" onClick={() => onTranslate("full")} disabled={!canTranslate} title="Update the glossary, then translate">
            <WandSparkles />
            <span className="max-sm:sr-only">Translate + Glossary</span>
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-1 gap-y-1 text-xs text-muted-foreground">
        <span className="mr-1">
          {selectedCount > 0 ? `${formatInteger(selectedCount)} selected` : `${formatInteger(translatedCount)} of ${formatInteger(chapters.length)} translated`}
          {" · "}Select
        </span>
        <SelectChip onClick={selectUntranslated} disabled={busy || translatedCount === chapters.length}>Untranslated</SelectChip>
        <SelectChip onClick={selectFromLastRead} disabled={busy || !lastRead}>From last read</SelectChip>
        <SelectChip onClick={() => setSelection(new Set())} disabled={busy || selectedCount === 0}>Clear</SelectChip>
        <span className="ml-auto hidden sm:inline">Shift-click to select a range</span>
      </div>
    </div>
  );

  return (
    <div className="grid gap-3">
      {toolbarSlot ? createPortal(toolbar, toolbarSlot) : toolbar}
      {chapterItems.length > 0 && (queueActive || counts.failed > 0) && (
        <div className={cn("grid gap-2 rounded-lg border bg-card px-3.5 py-3 text-sm", limitPaused && "border-warning/40 bg-warning/5")}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            {limitPaused ? (
              <Hourglass className="size-4 text-warning" />
            ) : queueActive ? (
              <Loader2 className="size-4 animate-spin text-muted-foreground" />
            ) : (
              <CircleAlert className="size-4 text-destructive" />
            )}
            <span className="font-medium">
              {limitPaused ? "Paused" : queueActive ? "Translating" : "Stopped"} {formatInteger(finished)} of {formatInteger(chapterItems.length)}
            </span>
            <span className="text-muted-foreground">
              {[
                counts.sending ? `${counts.sending} translating` : "",
                counts.glossaryStep ? `${counts.glossaryStep} in glossary step` : "",
                counts.waiting ? `${counts.waiting} waiting` : "",
                counts.limited ? `${counts.limited} held` : "",
                counts.pending ? `${counts.pending} queued` : "",
                counts.failed ? `${counts.failed} failed` : "",
                counts.aborted ? `${counts.aborted} aborted` : "",
                queueActive && bulk.following ? "more chapters on the way from the download" : "",
              ].filter(Boolean).join(" · ")}
            </span>
            {queueActive && (
              <Button type="button" variant="destructive" size="sm" className="ml-auto" onClick={abortBulkTranslation}>
                <Ban />
                Abort
              </Button>
            )}
            {!queueActive && counts.failed > 0 && (
              <Button type="button" variant="outline" size="sm" className="ml-auto" disabled={busy} onClick={() => void retryFailedChapters()}>
                Retry failed chapters
              </Button>
            )}
          </div>
          {limitPaused && bulk.limitResumeAt !== null && <LimitResumeNotice resumeAt={bulk.limitResumeAt} />}
          <div className="h-1 overflow-hidden rounded-full bg-muted">
            <div
              className={cn("h-full rounded-full transition-[width] duration-500", limitPaused ? "bg-warning" : "bg-success")}
              style={{ width: `${(finished / Math.max(1, chapterItems.length)) * 100}%` }}
            />
          </div>
        </div>
      )}

      <div className="overflow-hidden rounded-xl border bg-card">
        {visibleChapters.map((chapter, index) => (
          <ChapterRow
            key={chapter.filename}
            chapter={chapter}
            index={index}
            checked={selection.has(chapter.filename)}
            item={itemByFile.get(chapter.filename)}
            isLastRead={chapter.filename === lastRead}
            disabled={busy}
            onToggle={toggle}
            onOpen={open}
          />
        ))}
        {visibleChapters.length === 0 && (
          <div className="px-4 py-10 text-center text-sm text-muted-foreground">No chapters match your search.</div>
        )}
      </div>
    </div>
  );
}

/** When a queue paused by a used-up Codex usage window picks up again, counting down. */
function LimitResumeNotice({ resumeAt }: { resumeAt: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const interval = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(interval);
  }, []);
  const resume = new Date(resumeAt * 1000);
  const remainingMinutes = Math.max(0, Math.ceil((resume.getTime() - now) / 60_000));
  const hours = Math.floor(remainingMinutes / 60);
  const minutes = remainingMinutes % 60;
  const countdown = remainingMinutes === 0 ? "any moment now" : hours ? `in ${hours}h ${minutes}m` : `in ${minutes}m`;
  const time = resume.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  // A weekly window can be days away; a 5-hour one is always within the day.
  const when = hours >= 20 ? `${resume.toLocaleDateString([], { weekday: "short" })} ${time}` : time;
  return (
    <p className="text-xs text-muted-foreground">
      Codex usage limit reached. Resumes automatically at <span className="font-medium text-foreground">{when}</span>{" "}
      <span className="tabular-nums">({countdown})</span>. Abort to stop waiting.
    </p>
  );
}

function SelectChip({ children, onClick, disabled }: { children: string; onClick: () => void; disabled?: boolean }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="rounded-md px-1.5 py-0.5 font-medium text-foreground/80 hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
    >
      {children}
    </button>
  );
}

const ChapterRow = memo(function ChapterRow({
  chapter,
  index,
  checked,
  item,
  isLastRead,
  disabled,
  onToggle,
  onOpen,
}: {
  chapter: Chapter;
  index: number;
  checked: boolean;
  item?: BulkItem;
  isLastRead: boolean;
  disabled: boolean;
  onToggle: (index: number, checked: boolean, extendRange: boolean) => void;
  onOpen: (filename: string) => void;
}) {
  const number = chapterNumber(chapter.filename);
  const title = chapter.title.replace(/^\d+\s+/, "");
  return (
    <div
      id={`chapter-${chapter.filename}`}
      className={cn(
        "lazy-row flex items-center gap-3 border-b px-3 last:border-b-0 hover:bg-accent/50",
        checked && "bg-accent/40"
      )}
    >
      <input
        type="checkbox"
        className="size-4 shrink-0 accent-foreground"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onToggle(index, event.target.checked, (event.nativeEvent as MouseEvent).shiftKey)}
        aria-label={`Select ${chapter.title}`}
      />
      <button type="button" className="flex min-w-0 flex-1 items-center gap-3 py-2.5 text-left" onClick={() => onOpen(chapter.filename)}>
        <span className="w-9 shrink-0 text-xs tabular-nums text-muted-foreground">{number || ""}</span>
        <span className="min-w-0 flex-1">
          <span className={cn("block truncate text-sm", !chapter.translated && "text-foreground/75")}>{title}</span>
          {item?.status === "failed" && item.message && (
            <span className="mt-0.5 block text-xs text-destructive [overflow-wrap:anywhere]">{item.message}</span>
          )}
        </span>
        {isLastRead && <span className="hidden shrink-0 text-[11px] text-muted-foreground sm:inline">Last read</span>}
        <BulkBadge status={item?.status} phase={item?.phase} translated={chapter.translated} />
      </button>
    </div>
  );
});

function BulkBadge({ status, phase, translated }: { status?: BulkItem["status"]; phase?: BulkItem["phase"]; translated: boolean }) {
  const base = "inline-flex w-[5.5rem] shrink-0 items-center justify-end gap-1.5 text-xs";
  if (status === "translating" && phase === "waiting") {
    return (
      <span className={cn(base, "text-muted-foreground")} title="Glossary ready, waiting for a translation slot">
        <Clock className="size-3" />Waiting
      </span>
    );
  }
  if (status === "translating" && phase === "limit") {
    return (
      <span className={cn(base, "text-warning")} title="Waiting for the Codex usage limit to reset">
        <Hourglass className="size-3" />Limit
      </span>
    );
  }
  if (status === "translating" && phase === "glossary") {
    return <span className={cn(base, "text-foreground")}><Loader2 className="size-3 animate-spin" />Glossary</span>;
  }
  if (status === "translating") {
    return <span className={cn(base, "text-foreground")}><Loader2 className="size-3 animate-spin" />Translating</span>;
  }
  if (status === "pending") return <span className={cn(base, "text-muted-foreground")}>Queued</span>;
  if (status === "failed") return <span className={cn(base, "text-destructive")}>Failed</span>;
  if (status === "aborted" && !translated) return <span className={cn(base, "text-muted-foreground")}>Aborted</span>;
  if (translated || status === "done") {
    return <span className={cn(base, "text-success")}><span className="size-1.5 rounded-full bg-success" />Translated</span>;
  }
  return <span className={cn(base, "text-muted-foreground")}><span className="size-1.5 rounded-full border border-muted-foreground/60" />Raw</span>;
}
