import { memo, type ComponentType } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import {
  BookOpen,
  Download,
  Globe,
  Languages,
  Library,
  Loader2,
  Moon,
  PanelLeft,
  Plus,
  Settings,
  Sun,
  X,
} from "lucide-react";
import { BookCover } from "@/components/BookCover";
import { bookPath, displayTitle } from "@/appUtils";
import { cn } from "@/lib/utils";
import { useBook } from "@/state/book";
import { useLibraryContext } from "@/state/library";

type SidebarProps = {
  collapsed: boolean;
  mobileOpen: boolean;
  darkMode: boolean;
  onToggleCollapsed: () => void;
  onCloseMobile: () => void;
  onToggleTheme: () => void;
};

export function AppSidebar({ collapsed, mobileOpen, darkMode, onToggleCollapsed, onCloseMobile, onToggleTheme }: SidebarProps) {
  // On phones the sidebar is a drawer and always shows labels.
  const compact = collapsed && !mobileOpen;
  return (
    <>
      <div
        className={cn(
          "fixed inset-0 z-40 bg-black/50 transition-opacity md:hidden",
          mobileOpen ? "opacity-100" : "pointer-events-none opacity-0"
        )}
        onClick={onCloseMobile}
        aria-hidden
      />
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-50 flex w-64 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-[transform,width] duration-200 ease-out",
          "max-md:shadow-2xl md:translate-x-0",
          mobileOpen ? "translate-x-0" : "-translate-x-full",
          compact && "md:w-14"
        )}
        aria-label="Main navigation"
      >
        <div className={cn("flex h-14 shrink-0 items-center gap-2 px-3", compact && "md:justify-center md:px-0")}>
          <Link to="/" className={cn("flex min-w-0 flex-1 items-center gap-2.5 rounded-lg px-1.5 py-1", compact && "md:hidden")}>
            <span className="grid size-7 shrink-0 place-items-center rounded-full bg-primary text-primary-foreground">
              <Languages className="size-3.5" />
            </span>
            <span className="truncate text-[15px] font-semibold">Novel Translator</span>
          </Link>
          <button
            type="button"
            onClick={onToggleCollapsed}
            className="hidden size-8 shrink-0 place-items-center rounded-md text-muted-foreground hover:bg-sidebar-accent hover:text-foreground md:grid"
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <PanelLeft className="size-4" />
          </button>
          <button
            type="button"
            onClick={onCloseMobile}
            className="grid size-8 shrink-0 place-items-center rounded-md text-muted-foreground hover:bg-sidebar-accent md:hidden"
            aria-label="Close menu"
          >
            <X className="size-4" />
          </button>
        </div>

        <nav className="grid gap-0.5 px-2">
          <SidebarLink to="/" end icon={Plus} label="Add book" compact={compact} />
          <SidebarLink to="/books" icon={Library} label="Library" compact={compact} />
          <SidebarLink to="/browser" icon={Globe} label="Browser" compact={compact} />
        </nav>

        <RecentBooks compact={compact} />

        <div className="mt-auto grid gap-2 p-2">
          <ActiveJobs compact={compact} />
          <div className={cn("flex items-center gap-1 border-t border-sidebar-border pt-2", compact && "md:flex-col")}>
            <SidebarLink to="/settings" icon={Settings} label="Settings" compact={compact} className="flex-1" />
            <button
              type="button"
              onClick={onToggleTheme}
              className="grid size-9 shrink-0 place-items-center rounded-lg text-muted-foreground hover:bg-sidebar-accent hover:text-foreground"
              aria-label={darkMode ? "Use light theme" : "Use dark theme"}
              title={darkMode ? "Light theme" : "Dark theme"}
            >
              {darkMode ? <Sun className="size-4" /> : <Moon className="size-4" />}
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}

function SidebarLink({
  to,
  end,
  icon: Icon,
  label,
  compact,
  className,
}: {
  to: string;
  end?: boolean;
  icon: ComponentType<{ className?: string }>;
  label: string;
  compact: boolean;
  className?: string;
}) {
  return (
    <NavLink
      to={to}
      end={end}
      title={compact ? label : undefined}
      className={({ isActive }) =>
        cn(
          "flex h-9 items-center gap-3 rounded-lg px-3 text-sm text-sidebar-foreground/85 transition-colors hover:bg-sidebar-accent hover:text-sidebar-foreground",
          isActive && "bg-sidebar-accent font-medium text-sidebar-foreground",
          compact && "md:w-9 md:justify-center md:px-0",
          className
        )
      }
    >
      <Icon className="size-4 shrink-0" />
      <span className={cn("truncate", compact && "md:hidden")}>{label}</span>
    </NavLink>
  );
}

const RecentBooks = memo(function RecentBooks({ compact }: { compact: boolean }) {
  const { recentBooks, metadataByName } = useLibraryContext();
  const location = useLocation();
  const activeBook =
    location.pathname === "/book" || location.pathname === "/read"
      ? new URLSearchParams(location.search).get("book")
      : null;
  if (recentBooks.length === 0) return null;
  return (
    <div className={cn("mt-5 flex min-h-0 flex-col", compact && "md:hidden")}>
      <div className="px-5 pb-1.5 text-xs font-medium text-muted-foreground">Recent</div>
      <div className="scrollbar-thin flex min-h-0 flex-col gap-0.5 overflow-y-auto px-2">
        {recentBooks.map((name) => {
          const metadata = metadataByName[name];
          const title = displayTitle(metadata, name);
          return (
            <Link
              key={name}
              to={bookPath(name)}
              className={cn(
                "flex min-w-0 items-center gap-2.5 rounded-lg px-2 py-1.5 text-sm text-sidebar-foreground/85 hover:bg-sidebar-accent hover:text-sidebar-foreground",
                activeBook === name && "bg-sidebar-accent text-sidebar-foreground"
              )}
              title={title}
            >
              <BookCover url={metadata?.cover_url} title={title} className="h-7 w-5 shrink-0 rounded-[3px]" iconClassName="size-3" />
              <span className="min-w-0 truncate">{title}</span>
            </Link>
          );
        })}
      </div>
    </div>
  );
});

function ActiveJobs({ compact }: { compact: boolean }) {
  const { cancelScrape, scrapeState, metadataByName } = useLibraryContext();
  const { novel, queueActive, bulk, counts, metadata } = useBook();
  const chapterItems = bulk.items.filter((item) => item.mode !== "name");
  const translatedItems = chapterItems.filter((item) => item.status === "done" || item.status === "failed").length;
  const showTranslation = queueActive && chapterItems.length > 0;
  if (!scrapeState.running && !showTranslation) return null;

  return (
    <div className="grid gap-1.5">
      {scrapeState.running && (
        <JobCard
          to={scrapeState.novel ? bookPath(scrapeState.novel, "sources") : "/"}
          icon={Download}
          label={scrapeState.cancelling ? "Cancelling" : "Downloading"}
          detail={scrapeState.novel ? displayTitle(metadataByName[scrapeState.novel], scrapeState.novel) : scrapeState.message || "Starting..."}
          current={scrapeState.current}
          total={scrapeState.total}
          compact={compact}
          cancel={{ label: "Cancel download", pending: scrapeState.cancelling, onCancel: cancelScrape }}
        />
      )}
      {showTranslation && (
        <JobCard
          to={bookPath(novel)}
          icon={BookOpen}
          label={counts.limited > 0 && bulk.limitResumeAt !== null ? "Paused for usage limit" : "Translating"}
          detail={displayTitle(metadata, novel)}
          current={translatedItems}
          total={chapterItems.length}
          compact={compact}
        />
      )}
    </div>
  );
}

function JobCard({
  to,
  icon: Icon,
  label,
  detail,
  current,
  total,
  compact,
  cancel,
}: {
  to: string;
  icon: ComponentType<{ className?: string }>;
  label: string;
  detail: string;
  current: number;
  total: number;
  compact: boolean;
  cancel?: { label: string; pending: boolean; onCancel: () => void };
}) {
  const percent = total > 0 ? Math.min(100, Math.round((current / total) * 100)) : 0;
  if (compact) {
    return (
      <Link to={to} title={`${label}: ${detail} (${current}/${total})`} className="mx-auto hidden size-9 place-items-center rounded-lg bg-sidebar-accent md:grid">
        <Loader2 className="size-4 animate-spin text-muted-foreground" />
      </Link>
    );
  }
  // The link stretches over the whole card; the cancel button sits above it.
  return (
    <div className="relative grid gap-1.5 rounded-lg border border-sidebar-border bg-card/60 p-2.5 text-xs hover:bg-sidebar-accent">
      <div className="flex items-center gap-1.5 font-medium">
        <Icon className="size-3.5 text-muted-foreground" />
        <Link to={to} className="after:absolute after:inset-0 after:rounded-lg">{label}</Link>
        <span className="ml-auto tabular-nums text-muted-foreground">
          {total > 0 ? `${current}/${total}` : <Loader2 className="size-3 animate-spin" />}
        </span>
        {cancel && (
          <button
            type="button"
            onClick={cancel.onCancel}
            disabled={cancel.pending}
            className="relative z-10 -my-1 -mr-1 grid size-5 place-items-center rounded text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            aria-label={cancel.label}
            title={cancel.label}
          >
            <X className="size-3.5" />
          </button>
        )}
      </div>
      <div className="truncate text-muted-foreground">{detail}</div>
      <div className="h-1 overflow-hidden rounded-full bg-muted">
        <div className="h-full rounded-full bg-foreground/70 transition-[width] duration-500" style={{ width: `${total > 0 ? percent : 8}%` }} />
      </div>
    </div>
  );
}
