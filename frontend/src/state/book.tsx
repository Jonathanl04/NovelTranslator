import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
} from "react";
import { api } from "@/api";
import {
  clearReadingProgress,
  cleanGlossary,
  decodeContentDispositionFilename,
  errorMessage,
  getReadingProgress,
  saveReadingProgress,
} from "@/appUtils";
import { useBulkTranslation } from "@/hooks/useBulkTranslation";
import { useLibraryContext } from "@/state/library";
import { useOnServerChange } from "@/state/revision";
import { useStatus } from "@/state/status";
import type { BulkItem, BulkMode, Chapter, GlossaryEntry, NovelMetadata } from "@/types";

export type BulkCounts = {
  done: number;
  failed: number;
  aborted: number;
  pending: number;
  /** All chapters in progress; the three below split it by phase. */
  translating: number;
  glossaryStep: number;
  waiting: number;
  /** Holding a request until a used-up Codex usage window resets. */
  limited: number;
  sending: number;
};

type BookState = {
  novel: string;
  metadata: NovelMetadata | null;
  chapters: Chapter[];
  chaptersLoaded: boolean;
  loadError: string;
  translatedCount: number;
  glossary: GlossaryEntry[];
  setGlossary: Dispatch<SetStateAction<GlossaryEntry[]>>;
  saveGlossary: () => Promise<void>;
  bulk: ReturnType<typeof useBulkTranslation>;
  busy: boolean;
  queueActive: boolean;
  counts: BulkCounts;
  itemByFile: Map<string, BulkItem>;
  runTranslate: (mode: Exclude<BulkMode, "name">, filenames: string[]) => Promise<void>;
  abortBulkTranslation: () => Promise<void>;
  /** Queues the chapters that failed in the last run again, each in the mode it ran in. */
  retryFailedChapters: () => Promise<void>;
  exportEpub: () => Promise<void>;
  /** Download progress 0-1 while an export runs (NaN when the size is unknown), else null. */
  exportProgress: number | null;
  reloadChapters: () => Promise<void>;
  /** Loads the book again from scratch, after loadError. */
  retryLoad: () => void;
  /** Deletes without asking; callers confirm first. Resolves true on success. */
  deleteChapters: (filenames: string[]) => Promise<boolean>;
};

const BookContext = createContext<BookState | null>(null);

export function BookProvider({ novel, children }: { novel: string; children: ReactNode }) {
  const showStatus = useStatus();
  const { loadMetadata, metadataByName, scrapeState, touchRecent } = useLibraryContext();
  const [chapters, setChapters] = useState<Chapter[]>([]);
  const [chaptersLoaded, setChaptersLoaded] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [glossary, setGlossaryState] = useState<GlossaryEntry[]>([]);
  // The glossary as the server last sent it; differing means unsaved edits.
  const serverGlossaryJson = useRef("[]");
  const glossaryRef = useRef(glossary);
  glossaryRef.current = glossary;
  const setGlossary = setGlossaryState;
  const applyServerGlossary = useCallback((next: GlossaryEntry[]) => {
    serverGlossaryJson.current = JSON.stringify(next);
    setGlossaryState(next);
  }, []);
  const glossaryDirty = () => JSON.stringify(glossaryRef.current) !== serverGlossaryJson.current;
  const bookLoadId = useRef(0);
  const [exportProgress, setExportProgress] = useState<number | null>(null);
  const exportingRef = useRef(false);
  const novelRef = useRef(novel);
  novelRef.current = novel;

  const refreshGlossary = useCallback(async (isCurrent: () => boolean) => {
    if (!novelRef.current) return;
    const nextGlossary = await api.glossary(novelRef.current);
    // Don't overwrite entries the user is still editing.
    if (isCurrent() && !glossaryDirty()) applyServerGlossary(nextGlossary);
  }, [applyServerGlossary]);
  const refreshMetadata = useCallback(async (isCurrent: () => boolean) => {
    if (novelRef.current && isCurrent()) await loadMetadata(novelRef.current);
  }, [loadMetadata]);

  const bulk = useBulkTranslation({
    novel,
    onStatus: showStatus,
    onChapters: setChapters,
    onGlossaryRefresh: refreshGlossary,
    onMetadataRefresh: refreshMetadata,
  });
  const { clear: clearBulk, load: loadBulkState } = bulk;

  const loadChapters = useCallback(
    async (nextNovel: string) => {
      const loadId = ++bookLoadId.current;
      const isCurrent = () => bookLoadId.current === loadId;
      setChapters([]);
      setChaptersLoaded(false);
      setLoadError("");
      applyServerGlossary([]);
      clearBulk();
      if (!nextNovel) {
        setChaptersLoaded(true);
        return;
      }

      api.glossary(nextNovel)
        .then((nextGlossary) => {
          if (isCurrent()) applyServerGlossary(nextGlossary);
        })
        .catch(() => undefined);
      loadBulkState(nextNovel, isCurrent).catch((caught) => {
        if (isCurrent()) showStatus(errorMessage(caught), true);
      });
      loadMetadata(nextNovel).catch(() => undefined);

      try {
        const nextChapters = await api.chapters(nextNovel);
        if (!isCurrent()) return;
        setChapters(nextChapters);
      } catch (caught) {
        if (isCurrent()) setLoadError(errorMessage(caught));
      } finally {
        if (isCurrent()) setChaptersLoaded(true);
      }
    },
    [applyServerGlossary, clearBulk, loadBulkState, loadMetadata, showStatus]
  );

  useEffect(() => {
    void loadChapters(novel);
    if (novel) touchRecent(novel);
  }, [loadChapters, novel, touchRecent]);

  const retryLoad = useCallback(() => void loadChapters(novel), [loadChapters, novel]);

  const reloadChapters = useCallback(async () => {
    if (!novel) return;
    const nextChapters = await api.chapters(novel);
    if (novelRef.current !== novel) return;
    // Background reloads usually return the same list; keep the old array
    // so a long chapter table doesn't re-render for nothing.
    setChapters((current) => (JSON.stringify(current) === JSON.stringify(nextChapters) ? current : nextChapters));
  }, [novel]);

  // Pick up chapters and queue changes made outside this tab. While a run
  // is going, the bulk poll already reloads chapters as items finish.
  useOnServerChange(() => {
    if (!novel || !chaptersLoaded || bulk.manualBusy || bulk.running) return;
    reloadChapters().catch(() => undefined);
    bulk.sync().catch(() => undefined);
    const loadId = bookLoadId.current;
    refreshGlossary(() => bookLoadId.current === loadId).catch(() => undefined);
  });

  // Show chapters as a download into this book saves them.
  const scrapeTarget = scrapeState.novel || scrapeState.result?.novel || "";
  const scrapeSaved = scrapeState.stage === "done" ? -1 : scrapeState.stage === "cancelled" ? -2 : scrapeState.current;
  useEffect(() => {
    if (scrapeTarget !== novelRef.current || scrapeSaved === 0) return;
    reloadChapters().catch(() => undefined);
  }, [reloadChapters, scrapeSaved, scrapeTarget]);

  const busy = bulk.manualBusy || bulk.running;
  const counts = useMemo<BulkCounts>(() => {
    const next = { done: 0, failed: 0, aborted: 0, pending: 0, translating: 0, glossaryStep: 0, waiting: 0, limited: 0, sending: 0 };
    for (const item of bulk.items) {
      next[item.status] += 1;
      if (item.status !== "translating") continue;
      if (item.phase === "glossary") next.glossaryStep += 1;
      else if (item.phase === "waiting") next.waiting += 1;
      else if (item.phase === "limit") next.limited += 1;
      else next.sending += 1;
    }
    return next;
  }, [bulk.items]);
  const queueActive = !bulk.aborted && (bulk.running || counts.pending + counts.translating > 0);
  const itemByFile = useMemo(() => new Map(bulk.items.map((item) => [item.filename, item])), [bulk.items]);
  const translatedCount = useMemo(() => chapters.filter((chapter) => chapter.translated).length, [chapters]);

  const runTranslate = useCallback(
    async (mode: Exclude<BulkMode, "name">, filenames: string[]) => {
      if (!novel || busy || filenames.length === 0) return;
      const titles = new Map(chapters.map((chapter) => [chapter.filename, chapter.title]));
      const queue = filenames.map((filename) => ({
        filename,
        title: titles.get(filename) || filename,
        status: "pending" as const,
        mode,
      }));
      try {
        await bulk.start(queue);
      } catch (caught) {
        showStatus(errorMessage(caught), true);
      }
    },
    [bulk, busy, chapters, novel, showStatus]
  );

  const retryFailedChapters = useCallback(async () => {
    if (!novel || busy) return;
    const queue = bulk.items
      .filter((item) => item.status === "failed" && item.mode !== "name")
      .map((item) => ({ ...item, status: "pending" as const, message: undefined }));
    if (!queue.length) return;
    try {
      await bulk.start(queue);
    } catch (caught) {
      showStatus(errorMessage(caught), true);
    }
  }, [bulk, busy, novel, showStatus]);

  const abortBulkTranslation = useCallback(async () => {
    if (!novel || !bulk.running) return;
    try {
      await bulk.abort();
    } catch (caught) {
      showStatus(errorMessage(caught), true);
    }
  }, [bulk, novel, showStatus]);

  const { setSelection } = bulk;
  const deleteChapters = useCallback(
    async (filenames: string[]) => {
      if (!novel || filenames.length === 0) return false;
      try {
        const nextChapters = await api.deleteChapters(novel, filenames);
        // Move "last read" off a deleted chapter, to the next one that remains,
        // before anything renders against the new chapter list.
        const progress = getReadingProgress(novel);
        if (progress && filenames.includes(progress.chapter)) {
          const deleted = new Set(filenames);
          const at = chapters.findIndex((chapter) => chapter.filename === progress.chapter);
          const replacement =
            chapters.slice(at + 1).find((chapter) => !deleted.has(chapter.filename)) ||
            chapters.slice(0, Math.max(0, at)).reverse().find((chapter) => !deleted.has(chapter.filename));
          if (replacement) saveReadingProgress(novel, { chapter: replacement.filename, scrollTop: 0 });
          else clearReadingProgress(novel);
        }
        if (novelRef.current !== novel) return true;
        setChapters(nextChapters);
        setSelection((current) => {
          const next = new Set(current);
          for (const filename of filenames) next.delete(filename);
          return next;
        });
        showStatus(`Deleted ${filenames.length} ${filenames.length === 1 ? "chapter" : "chapters"}.`);
        loadMetadata(novel).catch(() => undefined);
        return true;
      } catch (caught) {
        showStatus(errorMessage(caught), true);
        return false;
      }
    },
    [chapters, loadMetadata, novel, setSelection, showStatus]
  );

  const saveGlossary = useCallback(async () => {
    try {
      const saved = await api.saveGlossary(novel, cleanGlossary(glossary));
      applyServerGlossary(saved);
      showStatus("Glossary saved.");
    } catch (caught) {
      showStatus(errorMessage(caught), true);
    }
  }, [applyServerGlossary, glossary, novel, showStatus]);

  const exportEpub = useCallback(async () => {
    if (!novel || exportingRef.current) return;
    exportingRef.current = true;
    setExportProgress(0);
    try {
      const response = await fetch(api.exportEpubUrl(novel));
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || "EPUB export failed");
      }
      const blob = await readWithProgress(response, setExportProgress);
      const disposition = response.headers.get("Content-Disposition") || "";
      const filename = decodeContentDispositionFilename(disposition) || `${novel}.epub`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      // Revoking right after click() can cancel the save in some browsers.
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
      showStatus(`Exported ${filename}.`);
    } catch (caught) {
      showStatus(errorMessage(caught), true);
    } finally {
      exportingRef.current = false;
      setExportProgress(null);
    }
  }, [novel, showStatus]);

  const metadata = metadataByName[novel] ?? null;
  const value = useMemo<BookState>(
    () => ({
      novel, metadata, chapters, chaptersLoaded, loadError, translatedCount, glossary, setGlossary, saveGlossary,
      bulk, busy, queueActive, counts, itemByFile, runTranslate, abortBulkTranslation, retryFailedChapters, exportEpub,
      reloadChapters, retryLoad, deleteChapters, exportProgress,
    }),
    [
      novel, metadata, chapters, chaptersLoaded, loadError, translatedCount, glossary, saveGlossary, bulk, busy,
      queueActive, counts, itemByFile, runTranslate, abortBulkTranslation, retryFailedChapters, exportEpub, reloadChapters,
      retryLoad, deleteChapters, exportProgress,
    ]
  );

  return <BookContext.Provider value={value}>{children}</BookContext.Provider>;
}

async function readWithProgress(response: Response, onProgress: (fraction: number) => void): Promise<Blob> {
  const total = Number(response.headers.get("Content-Length")) || 0;
  if (!response.body) return response.blob();
  const reader = response.body.getReader();
  const parts: Uint8Array[] = [];
  let loaded = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    loaded += value.byteLength;
    onProgress(total ? loaded / total : NaN);
  }
  return new Blob(parts as BlobPart[], { type: response.headers.get("Content-Type") || "application/epub+zip" });
}

export function useBook() {
  const book = useContext(BookContext);
  if (!book) throw new Error("useBook must be used inside BookProvider");
  return book;
}
