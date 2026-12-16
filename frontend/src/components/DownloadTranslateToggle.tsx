import { useState } from "react";
import { Languages } from "lucide-react";
import { getDownloadTranslateMode, saveDownloadTranslateMode } from "@/appUtils";
import { cn } from "@/lib/utils";
import type { DownloadTranslateMode } from "@/types";

const OPTIONS: { mode: DownloadTranslateMode; label: string; title: string }[] = [
  { mode: "", label: "Download only", title: "Only download the chapters" },
  { mode: "full", label: "Translate + Glossary", title: "Update the glossary, then translate each chapter as soon as it is downloaded" },
];

/** The download forms' choice, remembered between visits. */
export function useDownloadTranslateMode() {
  const [mode, setMode] = useState<DownloadTranslateMode>(getDownloadTranslateMode);
  function change(next: DownloadTranslateMode) {
    setMode(next);
    saveDownloadTranslateMode(next);
  }
  return [mode, change] as const;
}

/** Whether a download also translates chapters as they arrive. */
export function DownloadTranslateToggle({
  mode,
  onChange,
  disabled,
  className,
}: {
  mode: DownloadTranslateMode;
  onChange: (mode: DownloadTranslateMode) => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <div
      role="radiogroup"
      aria-label="After each chapter downloads"
      className={cn("flex max-w-full items-center gap-0.5 rounded-lg bg-muted/60 p-0.5 text-xs", className)}
    >
      <Languages className="mx-1.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
      {OPTIONS.map((option) => (
        <button
          key={option.mode || "none"}
          type="button"
          role="radio"
          aria-checked={mode === option.mode}
          title={option.title}
          disabled={disabled}
          onClick={() => onChange(option.mode)}
          className={cn(
            "h-6 whitespace-nowrap rounded-md px-2 font-medium text-muted-foreground transition-colors hover:text-foreground disabled:pointer-events-none disabled:opacity-50",
            mode === option.mode && "bg-card text-foreground shadow-sm"
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
