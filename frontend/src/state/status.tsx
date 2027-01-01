import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { CircleAlert, CircleCheck, X } from "lucide-react";
import { cn } from "@/lib/utils";

type Toast = { id: number; message: string; error: boolean };
type ShowStatus = (message: string, isError?: boolean) => void;

const StatusContext = createContext<ShowStatus>(() => undefined);

const MAX_TOASTS = 3;

// Toasts live in their own provider so a new message re-renders only the
// toaster, not the page that reported it.
export function StatusProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(0);

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const showStatus = useCallback<ShowStatus>((message, isError = false) => {
    if (!message) return;
    const id = ++nextId.current;
    setToasts((current) => {
      if (current.some((toast) => toast.message === message && toast.error === isError)) return current;
      return [...current, { id, message, error: isError }].slice(-MAX_TOASTS);
    });
  }, []);

  return (
    <StatusContext.Provider value={showStatus}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed inset-x-0 bottom-0 z-[60] flex flex-col items-center gap-2 p-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:items-end"
      >
        {toasts.map((toast) => (
          <ToastItem key={toast.id} toast={toast} onDismiss={dismiss} />
        ))}
      </div>
    </StatusContext.Provider>
  );
}

function ToastItem({ toast, onDismiss }: { toast: Toast; onDismiss: (id: number) => void }) {
  useEffect(() => {
    let remaining = toast.error ? 6000 : 4000;
    let started = 0;
    let timer: number | undefined;
    function updateTimer() {
      if (timer !== undefined) {
        window.clearTimeout(timer);
        remaining -= performance.now() - started;
        timer = undefined;
      }
      if (!document.hidden) {
        started = performance.now();
        timer = window.setTimeout(() => onDismiss(toast.id), remaining);
      }
    }
    updateTimer();
    document.addEventListener("visibilitychange", updateTimer);
    return () => {
      document.removeEventListener("visibilitychange", updateTimer);
      window.clearTimeout(timer);
    };
  }, [onDismiss, toast]);

  const Icon = toast.error ? CircleAlert : CircleCheck;
  return (
    <div
      role={toast.error ? "alert" : "status"}
      className="pointer-events-auto flex w-full max-w-sm animate-in items-start gap-2.5 rounded-lg border bg-popover px-3.5 py-3 text-sm text-popover-foreground shadow-lg fade-in slide-in-from-bottom-2"
    >
      <Icon className={cn("mt-0.5 size-4 shrink-0", toast.error ? "text-destructive" : "text-success")} />
      <p className="min-w-0 flex-1 [overflow-wrap:anywhere]">{toast.message}</p>
      <button
        type="button"
        className="-m-1 rounded p-1 text-muted-foreground hover:text-foreground"
        onClick={() => onDismiss(toast.id)}
        aria-label="Dismiss"
      >
        <X className="size-3.5" />
      </button>
    </div>
  );
}

export function useStatus() {
  return useContext(StatusContext);
}
