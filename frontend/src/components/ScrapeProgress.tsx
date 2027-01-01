import { Link } from "react-router-dom";
import { Languages, Loader2, X } from "lucide-react";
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
  if (!state.running) return null;
  const percent = state.total > 0 ? Math.min(100, Math.round((state.current / state.total) * 100)) : 0;

  return (
    <div className={cn("grid gap-2 rounded-lg border bg-card px-3.5 py-3 text-sm", className)}>
      <div className="flex items-center gap-2">
        <Loader2 className="size-4 shrink-0 animate-spin text-muted-foreground" />
        <span className="min-w-0 flex-1 truncate" title={state.message}>
          {state.message || state.stage}
        </span>
        {state.total > 0 && (
          <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
            {formatInteger(state.current)} / {formatInteger(state.total)}
          </span>
        )}
        {onCancel && (
          <Button type="button" variant="ghost" size="sm" className="-my-1 shrink-0" disabled={state.cancelling} onClick={onCancel}>
            <X />
            {state.cancelling ? "Cancelling" : "Cancel"}
          </Button>
        )}
      </div>
      {state.translate_mode && (state.result?.novel || state.novel) && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Languages className="size-3.5 shrink-0" />
          <span className="min-w-0 flex-1 truncate">
            Translating chapters as they download · {formatInteger(state.translate_queued ?? 0)} queued
          </span>
          <Link to={bookPath(state.result?.novel || state.novel)} className="shrink-0 font-medium text-foreground underline-offset-4 hover:underline">
            View progress
          </Link>
        </div>
      )}
      <div className="h-1 overflow-hidden rounded-full bg-muted">
        <div
          className="h-full rounded-full bg-foreground/70 transition-[width] duration-500"
          style={{ width: `${state.total > 0 ? percent : 10}%` }}
        />
      </div>
    </div>
  );
}
