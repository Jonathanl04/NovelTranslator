import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/api";
import type { BulkItem, BulkTranslationState, Chapter, Usage } from "@/types";

type Options = {
  novel: string;
  onStatus: (message: string, isError?: boolean) => void;
  onChapters: (chapters: Chapter[]) => void;
  onUsage?: (usage: Usage) => void;
  onGlossaryRefresh: (isCurrent: () => boolean) => Promise<void>;
  onMetadataRefresh: (isCurrent: () => boolean) => Promise<void>;
};

function selectionFor(items: BulkItem[]) {
  return new Set(
    items
      .filter((item) => item.status === "pending" || item.status === "translating")
      .filter((item) => item.mode !== "name")
      .map((item) => item.filename)
  );
}

export function progress(state: BulkTranslationState) {
  const current = state.items.filter((item) => item.status === "done" || item.status === "failed").length;
  return `Translating ${current}/${state.items.length} chapters...`;
}

export function useBulkTranslation({
  novel,
  onStatus,
  onChapters,
  onUsage,
  onGlossaryRefresh,
  onMetadataRefresh,
}: Options) {
  const [items, setItems] = useState<BulkItem[]>([]);
  const [selection, setSelection] = useState<Set<string>>(new Set());
  const [running, setRunning] = useState(false);
  const [aborted, setAborted] = useState(false);
  const [limitResumeAt, setLimitResumeAt] = useState<number | null>(null);
  const [following, setFollowing] = useState(false);
  const [manualBusy, setManualBusy] = useState(false);
  const previous = useRef<BulkTranslationState | null>(null);
  const previousJson = useRef("");
  const generation = useRef(0);

  const currentRequest = useCallback(() => {
    const requestGeneration = generation.current;
    return () => generation.current === requestGeneration;
  }, []);

  useEffect(() => () => { generation.current += 1; }, []);

  const applyState = useCallback((state: BulkTranslationState) => {
    previous.current = state;
    previousJson.current = JSON.stringify(state);
    setItems(state.items);
    setRunning(state.running);
    setAborted(state.aborted);
    setLimitResumeAt(state.limit_resume_at ?? null);
    setFollowing(Boolean(state.following));
    setSelection(selectionFor(state.items));
  }, []);

  const load = useCallback(async (nextNovel: string, isCurrent: () => boolean = () => true) => {
    generation.current += 1;
    const requestIsCurrent = currentRequest();
    setManualBusy(false);
    if (!nextNovel) {
      if (!isCurrent()) return;
      previous.current = null;
      previousJson.current = "";
      setItems([]);
      setRunning(false);
      setAborted(false);
      setLimitResumeAt(null);
      setFollowing(false);
      setSelection(new Set());
      return;
    }
    const state = await api.bulkTranslation(nextNovel);
    if (!isCurrent() || !requestIsCurrent()) return;
    applyState(state);
  }, [applyState, currentRequest]);

  const refresh = useCallback(async (state: BulkTranslationState, previousState: BulkTranslationState | null, isCurrent: () => boolean) => {
    const changed = !previousState || JSON.stringify(previousState.items) !== JSON.stringify(state.items);
    const finished = previousState?.running && !state.running;
    if (!changed && !finished) return;
    const [chapters, usage] = await Promise.all([api.chapters(novel), onUsage ? api.usage() : Promise.resolve(null)]);
    if (!isCurrent()) return;
    onChapters(chapters);
    if (usage && onUsage) onUsage(usage);
    if (state.items.some((item) => item.status === "done" || item.status === "failed" || item.status === "aborted")) {
      await onGlossaryRefresh(isCurrent);
    }
    if (!isCurrent()) return;
    if (finished || state.items.some((item) => item.mode === "name" && item.status === "done")) await onMetadataRefresh(isCurrent);
    if (!isCurrent()) return;
    if (finished) {
      onStatus(
        state.aborted ? "Bulk translation aborted." : state.items.some((item) => item.status === "failed") ? "Bulk translation stopped after a failure." : "Bulk translation complete.",
        state.items.some((item) => item.status === "failed")
      );
    }
  }, [novel, onChapters, onGlossaryRefresh, onMetadataRefresh, onStatus, onUsage]);

  useEffect(() => {
    if (!novel || !running) return;
    let active = true;
    let pending = false;
    let lastError = "";
    const isCurrent = currentRequest();
    const interval = window.setInterval(() => {
      if (pending || !isCurrent()) return;
      pending = true;
      api.bulkTranslation(novel).then(async (state) => {
        if (!active || !isCurrent()) return;
        lastError = "";
        // Most polls return the same state; skip them so nothing re-renders.
        if (JSON.stringify(state) === previousJson.current) return;
        const previousState = previous.current;
        applyState(state);
        await refresh(state, previousState, isCurrent);
      }).catch((error: unknown) => {
        // Applying progress can clean up this effect while its refresh is still in flight.
        const message = error instanceof Error ? error.message : String(error);
        if (isCurrent() && message !== lastError) onStatus(message, true);
        lastError = message;
      }).finally(() => { pending = false; });
    }, 1500);
    return () => { active = false; window.clearInterval(interval); };
  }, [applyState, currentRequest, novel, onStatus, refresh, running]);

  /** Applies the server's queue state if it changed, e.g. a run started in another tab. */
  const sync = useCallback(async () => {
    if (!novel) return;
    const isCurrent = currentRequest();
    const state = await api.bulkTranslation(novel);
    if (!isCurrent() || JSON.stringify(state) === previousJson.current) return;
    const previousState = previous.current;
    applyState(state);
    await refresh(state, previousState, isCurrent);
  }, [applyState, currentRequest, novel, refresh]);

  const start = useCallback(async (queue: BulkItem[]) => {
    if (!novel || running || manualBusy) return;
    const isCurrent = currentRequest();
    setItems(queue);
    setSelection(new Set(queue.map((item) => item.filename)));
    setManualBusy(true);
    try {
      const state = await api.startBulkTranslation(novel, queue);
      if (!isCurrent()) return;
      applyState(state);
      if (!state.running) setSelection(new Set());
      onStatus(`Queued ${queue.length} ${queue.length === 1 ? "chapter" : "chapters"} for translation.`);
    } catch (error) {
      if (isCurrent()) throw error;
    } finally {
      if (isCurrent()) setManualBusy(false);
    }
  }, [applyState, currentRequest, manualBusy, novel, onStatus, running]);

  const abort = useCallback(async () => {
    if (!novel || !running) return;
    const isCurrent = currentRequest();
    try {
      const state = await api.abortBulkTranslation(novel);
      if (!isCurrent()) return;
      const previousState = previous.current;
      applyState(state);
      await refresh(state, previousState, isCurrent);
    } catch (error) {
      if (isCurrent()) throw error;
    }
  }, [applyState, currentRequest, novel, refresh, running]);

  const clear = useCallback(() => {
    generation.current += 1;
    setManualBusy(false);
    previous.current = null;
    previousJson.current = "";
    setItems([]);
    setRunning(false);
    setAborted(false);
    setLimitResumeAt(null);
    setFollowing(false);
    setSelection(new Set());
  }, []);

  return useMemo(
    () => ({ aborted, abort, clear, following, items, limitResumeAt, load, manualBusy, running, selection, setSelection, start, sync }),
    [aborted, abort, clear, following, items, limitResumeAt, load, manualBusy, running, selection, start, sync]
  );
}
