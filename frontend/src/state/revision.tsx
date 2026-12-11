import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "@/api";

const POLL_MS = 2000;

const RevisionContext = createContext<number | null>(null);

/**
 * Polls the server's change counter so views can reload when data changes
 * elsewhere (another tab, a background job), without a browser refresh.
 * Polling pauses while the tab is hidden and resumes at once when it returns.
 */
export function RevisionProvider({ children }: { children: ReactNode }) {
  const [revision, setRevision] = useState<number | null>(null);

  useEffect(() => {
    let active = true;
    let pending = false;
    const check = () => {
      if (pending || document.visibilityState === "hidden") return;
      pending = true;
      api.revision()
        .then((next) => { if (active) setRevision(next.revision); })
        .catch(() => undefined)
        .finally(() => { pending = false; });
    };
    check();
    const interval = window.setInterval(check, POLL_MS);
    document.addEventListener("visibilitychange", check);
    window.addEventListener("focus", check);
    return () => {
      active = false;
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("focus", check);
    };
  }, []);

  return <RevisionContext.Provider value={revision}>{children}</RevisionContext.Provider>;
}

/** Calls onChange whenever server data changes after the first poll. */
export function useOnServerChange(onChange: () => void) {
  const revision = useContext(RevisionContext);
  const callback = useRef(onChange);
  callback.current = onChange;
  const seen = useRef<number | null>(null);

  useEffect(() => {
    if (revision === null) return;
    const previous = seen.current;
    seen.current = revision;
    // The first value is a baseline: views load their own data on mount.
    if (previous !== null && previous !== revision) callback.current();
  }, [revision]);
}
