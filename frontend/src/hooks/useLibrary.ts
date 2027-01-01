import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/api";
import type { DownloadTranslateMode, NovelMetadata, QidianAuthState, ScrapeState } from "@/types";
import { useOnServerChange } from "@/state/revision";
import { clearReadingProgress, errorMessage, forgetRecentBook, getRecentBooks, pushRecentBook } from "@/appUtils";

const SOURCE_LANGUAGE_TITLE_RE = /[㐀-鿿가-힯]/u;

const emptyScrapeState: ScrapeState = {
  running: false,
  stage: "idle",
  current: 0,
  total: 0,
  message: "",
  novel: "",
  result: null,
  error: "",
  cancelling: false,
};

export type ScrapeRequest = {
  url: string;
  start: number;
  end: number;
  novel?: string;
  chapter_offset?: number;
  translate_mode?: DownloadTranslateMode;
};

export function useLibrary(onStatus: (message: string, isError?: boolean) => void) {
  const [novels, setNovels] = useState<string[]>([]);
  const [metadataByName, setMetadataByName] = useState<Record<string, NovelMetadata>>({});
  const [loaded, setLoaded] = useState(false);
  const [scrapeState, setScrapeState] = useState<ScrapeState>(emptyScrapeState);
  const [qidianAuth, setQidianAuth] = useState<QidianAuthState>({ logged_in: false });
  const [recent, setRecent] = useState<string[]>(getRecentBooks);
  const awaitingScrapeResult = useRef(false);
  const [loadVersion, setLoadVersion] = useState(0);
  const [loadError, setLoadError] = useState("");
  const reload = useCallback(() => setLoadVersion((version) => version + 1), []);
  const dismissLoadError = useCallback(() => setLoadError(""), []);

  const applyLibrary = useCallback((library: { novels: string[]; metadata: Record<string, NovelMetadata> }) => {
    // Background reloads usually return the same data; keep the old objects
    // so nothing re-renders for nothing.
    setNovels((current) => (JSON.stringify(current) === JSON.stringify(library.novels) ? current : library.novels));
    setMetadataByName((current) => (JSON.stringify(current) === JSON.stringify(library.metadata) ? current : library.metadata));
    setLoaded(true);
  }, []);

  const loadMetadata = useCallback(async (name: string) => {
    const metadata = await api.novel(name);
    setMetadataByName((current) => ({ ...current, [name]: metadata }));
    return metadata;
  }, []);

  const refresh = useCallback(async () => {
    applyLibrary(await api.libraryMetadata());
  }, [applyLibrary]);

  useEffect(() => {
    let active = true;
    Promise.all([api.libraryMetadata(), api.scrapeState(), api.qidianAuth()])
      .then(([library, nextScrapeState, nextQidianAuth]) => {
        if (!active) return;
        setLoadError("");
        applyLibrary(library);
        setScrapeState(nextScrapeState);
        setQidianAuth(nextQidianAuth);
      })
      .catch((error) => {
        if (!active) return;
        setLoaded(true);
        setLoadError(errorMessage(error));
      });
    return () => { active = false; };
  }, [applyLibrary, loadVersion, onStatus]);

  const pendingTitleSignature = Object.values(metadataByName)
    .filter((metadata) =>
      metadata.translated_name === metadata.name && SOURCE_LANGUAGE_TITLE_RE.test(metadata.name)
    )
    .map((metadata) => metadata.name)
    .sort()
    .join("|");

  // Title translations are queued by the metadata endpoint. Poll only while a
  // source-language title is unresolved, with a cap to avoid retrying forever.
  useEffect(() => {
    if (!pendingTitleSignature) return;
    let active = true;
    let attempts = 0;
    let timer: number | null = null;
    const poll = () => {
      timer = window.setTimeout(() => {
        attempts += 1;
        api.libraryMetadata()
          .then((library) => {
            if (!active) return;
            applyLibrary(library);
            if (attempts < 30) poll();
          })
          .catch(() => {
            if (active && attempts < 30) poll();
          });
      }, 3_000);
    };
    poll();
    return () => {
      active = false;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [applyLibrary, pendingTitleSignature]);

  // Pick up books, chapters and downloads changed outside this tab.
  useOnServerChange(() => {
    refresh().catch(() => undefined);
    if (!scrapeState.running) api.scrapeState().then(setScrapeState).catch(() => undefined);
  });

  useEffect(() => {
    if (!scrapeState.running) return;
    let active = true;
    let pending = false;
    let lastError = "";
    const interval = window.setInterval(async () => {
      if (pending) return;
      pending = true;
      try {
        const state = await api.scrapeState();
        if (active) setScrapeState(state);
        lastError = "";
      } catch (error) {
        const message = errorMessage(error);
        if (active && message !== lastError) onStatus(message, true);
        lastError = message;
      } finally {
        pending = false;
      }
    }, 1000);
    return () => { active = false; window.clearInterval(interval); };
  }, [onStatus, scrapeState.running]);

  useEffect(() => {
    // The server retains the last result. Only announce jobs this tab
    // started or observed running, never historical results on page load.
    if (scrapeState.running) {
      awaitingScrapeResult.current = true;
      return;
    }
    if (!awaitingScrapeResult.current) return;
    awaitingScrapeResult.current = false;
    if (scrapeState.stage === "failed") {
      onStatus(scrapeState.message || scrapeState.error, true);
      return;
    }
    if (scrapeState.stage === "cancelled") {
      refresh()
        .then(() => onStatus(scrapeState.message || "Download cancelled."))
        .catch((error) => onStatus(errorMessage(error), true));
      return;
    }
    const result = scrapeState.result;
    if (scrapeState.stage !== "done" || !result) return;
    refresh()
      .then(() => onStatus(`Downloaded ${result.chapter_count} ${result.chapter_count === 1 ? "chapter" : "chapters"} for ${result.novel}.`))
      .catch((error) => onStatus(errorMessage(error), true));
  }, [onStatus, refresh, scrapeState]);

  const runScrape = useCallback(async (request: ScrapeRequest) => {
    if (scrapeState.running) return false;
    try {
      const state = await api.scrape(request);
      awaitingScrapeResult.current = true;
      setScrapeState(state);
      return true;
    } catch (error) {
      onStatus(errorMessage(error), true);
      return false;
    }
  }, [onStatus, scrapeState.running]);

  const cancelScrape = useCallback(async () => {
    try { setScrapeState(await api.cancelScrape()); }
    catch (error) { onStatus(errorMessage(error), true); }
  }, [onStatus]);

  const touchRecent = useCallback((name: string) => {
    setRecent((current) => (current[0] === name ? current : pushRecentBook(name)));
  }, []);

  const deleteBook = useCallback(async (name: string) => {
    const title = metadataByName[name]?.translated_name || name;
    if (!window.confirm(`Delete "${title}" and all local files for this book?`)) return false;
    try {
      await api.deleteNovel(name);
      clearReadingProgress(name);
      setRecent(forgetRecentBook(name));
      setNovels((current) => current.filter((item) => item !== name));
      setMetadataByName((current) => {
        const next = { ...current };
        delete next[name];
        return next;
      });
      onStatus(`Deleted ${title}.`);
      return true;
    } catch (error) {
      onStatus(errorMessage(error), true);
      return false;
    }
  }, [metadataByName, onStatus]);

  const saveQidianCookies = useCallback(async (cookies: string) => {
    try { setQidianAuth(await api.qidianSetCookies(cookies)); onStatus("Qidian cookies saved."); }
    catch (error) { onStatus(errorMessage(error), true); }
  }, [onStatus]);

  const logoutQidian = useCallback(async () => {
    try { setQidianAuth(await api.qidianLogout()); }
    catch (error) { onStatus(errorMessage(error), true); }
  }, [onStatus]);

  // The Browser page saves Qidian cookies on the server as you log in there.
  const refreshQidianAuth = useCallback(async () => {
    try { setQidianAuth(await api.qidianAuth()); }
    catch (error) { onStatus(errorMessage(error), true); }
  }, [onStatus]);

  const recentBooks = useMemo(() => recent.filter((name) => name in metadataByName), [metadataByName, recent]);

  return useMemo(() => ({
    cancelScrape, deleteBook, dismissLoadError, loaded, loadError, loadMetadata, logoutQidian, metadataByName, novels, qidianAuth, recentBooks, refresh,
    refreshQidianAuth, reload, runScrape, saveQidianCookies, scrapeState, touchRecent,
  }), [
    cancelScrape, deleteBook, dismissLoadError, loaded, loadError, loadMetadata, logoutQidian, metadataByName, novels, qidianAuth, recentBooks, refresh,
    refreshQidianAuth, reload, runScrape, saveQidianCookies, scrapeState, touchRecent,
  ]);
}

export type Library = ReturnType<typeof useLibrary>;
