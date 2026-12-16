import { Link } from "react-router-dom";
import { Ban, CircleAlert, CircleCheck, Languages, Loader2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { bookPath, formatInteger } from "@/appUtils";
import { cn } from "@/lib/utils";
import type { ScrapeState } from "@/types";

/** Live status of the server's single download job. */
export function ScrapeProgress({
  state,
  onCancel,
  className,
}: {
  state: ScrapeState;
  onCancel?: () => void;
  className?: string;
}) {
  if (!state.running && state.stage !== "done" && state.stage !== "failed" && state.stage !== "cancelled") return null;
  const failed = state.stage === "failed";
  const cancelled = state.stage === "cancelled";
  const percent = state.total > 0 ? Math.min(100, Math.round((state.current / state.total) * 100)) : 0;
  const Icon = state.running ? Loader2 : failed ? CircleAlert : cancelled ? Ban : CircleCheck;

  return (
    <div className={cn("grid gap-2 rounded-lg border bg-card px-3.5 py-3 text-sm", className)}>
      <div className="flex items-center gap-2">
        <Icon
          className={cn(
            "size-4 shrink-0",
            (state.running || cancelled) && "text-muted-foreground",
            state.running && "animate-spin",
            failed && "text-destructive",
            state.stage === "done" && "text-success"
          )}
        />
        <span className={cn("min-w-0 flex-1 truncate", failed && "text-destructive")} title={state.message}>
          {state.message || state.stage}
        </span>
        {state.total > 0 && state.running && (
          <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
            {formatInteger(state.current)} / {formatInteger(state.total)}
          </span>
        )}
        {state.running && onCancel && (
          <Button type="button" variant="ghost" size="sm" className="-my-1 shrink-0" disabled={state.cancelling} onClick={onCancel}>
            <X />
            {state.cancelling ? "Cancelling" : "Cancel"}
          </Button>
        )}
        {!state.running && (state.stage === "done" || cancelled) && (state.result?.novel || state.novel) && (
          <Link to={bookPath(state.result?.novel || state.novel)} className="shrink-0 text-xs font-medium underline-offset-4 hover:underline">
            Open book
          </Link>
        )}
      </div>
      {state.translate_mode && (state.result?.novel || state.novel) && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Languages className="size-3.5 shrink-0" />
          <span className="min-w-0 flex-1 truncate">
            {state.running
              ? `Translating chapters as they download · ${formatInteger(state.translate_queued ?? 0)} queued`
              : `${formatInteger(state.translate_queued ?? 0)} ${state.translate_queued === 1 ? "chapter" : "chapters"} sent to translation`}
            {state.translate_mode === "full" ? " with glossary updates" : ""}
          </span>
          <Link to={bookPath(state.result?.novel || state.novel)} className="shrink-0 font-medium text-foreground underline-offset-4 hover:underline">
            View progress
          </Link>
        </div>
      )}
      {state.running && (
        <div className="h-1 overflow-hidden rounded-full bg-muted">
          <div
            className="h-full rounded-full bg-foreground/70 transition-[width] duration-500"
            style={{ width: `${state.total > 0 ? percent : 10}%` }}
          />
        </div>
      )}
    </div>
  );
}
