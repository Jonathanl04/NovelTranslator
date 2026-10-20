import { Link } from "react-router-dom";
import { CircleAlert, CircleCheck, Loader2 } from "lucide-react";
import { bookPath, formatInteger } from "@/appUtils";
import { cn } from "@/lib/utils";
import type { ScrapeState } from "@/types";

/** Live status of the server's single download job. */
export function ScrapeProgress({ state, className }: { state: ScrapeState; className?: string }) {
  if (!state.running && state.stage !== "done" && state.stage !== "failed") return null;
  const failed = state.stage === "failed";
  const percent = state.total > 0 ? Math.min(100, Math.round((state.current / state.total) * 100)) : 0;
  const Icon = state.running ? Loader2 : failed ? CircleAlert : CircleCheck;

  return (
    <div className={cn("grid gap-2 rounded-lg border bg-card px-3.5 py-3 text-sm", className)}>
      <div className="flex items-center gap-2">
        <Icon className={cn("size-4 shrink-0", state.running && "animate-spin text-muted-foreground", failed && "text-destructive", state.stage === "done" && "text-success")} />
        <span className={cn("min-w-0 flex-1 truncate", failed && "text-destructive")} title={state.message}>
          {state.message || state.stage}
        </span>
        {state.total > 0 && state.running && (
          <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
            {formatInteger(state.current)} / {formatInteger(state.total)}
          </span>
        )}
        {state.stage === "done" && state.result && (
          <Link to={bookPath(state.result.novel)} className="shrink-0 text-xs font-medium underline-offset-4 hover:underline">
            Open book
          </Link>
        )}
      </div>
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
