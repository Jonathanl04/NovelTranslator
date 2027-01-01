import { memo, useDeferredValue, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Library, Plus, Search } from "lucide-react";
import { BookCover } from "@/components/BookCover";
import { EmptyState, Page, PageHeader, PageSpinner } from "@/components/Page";
import { Button } from "@/components/ui/button";
import { bookPath, displayDescription, displayTitle, formatInteger, sourceHost } from "@/appUtils";
import { cn } from "@/lib/utils";
import { useLibraryContext } from "@/state/library";
import type { NovelMetadata } from "@/types";

type Sort = "recent" | "name" | "progress";

const SORTS: { value: Sort; label: string }[] = [
  { value: "recent", label: "Recent" },
  { value: "name", label: "A–Z" },
  { value: "progress", label: "Progress" },
];

export function LibraryPage() {
  const { loaded, metadataByName, novels } = useLibraryContext();
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<Sort>("recent");
  const deferredQuery = useDeferredValue(query);

  const books = useMemo(() => {
    const normalized = deferredQuery.trim().toLocaleLowerCase();
    const matched = normalized
      ? novels.filter((name) => `${name} ${metadataByName[name]?.translated_name || ""}`.toLocaleLowerCase().includes(normalized))
      : [...novels];
    if (sort === "recent") {
      matched.sort((a, b) => (metadataByName[b]?.updated_at || 0) - (metadataByName[a]?.updated_at || 0));
    } else if (sort === "name") {
      matched.sort((a, b) => displayTitle(metadataByName[a], a).localeCompare(displayTitle(metadataByName[b], b)));
    } else {
      const ratio = (name: string) => {
        const metadata = metadataByName[name];
        return metadata?.chapter_count ? metadata.translated_count / metadata.chapter_count : 0;
      };
      matched.sort((a, b) => ratio(b) - ratio(a));
    }
    return matched;
  }, [deferredQuery, metadataByName, novels, sort]);

  const totalTranslated = useMemo(
    () => Object.values(metadataByName).reduce((sum, metadata) => sum + (metadata.translated_count || 0), 0),
    [metadataByName]
  );

  return (
    <Page>
      <PageHeader
        title="Library"
        description={
          novels.length
            ? `${formatInteger(novels.length)} books · ${formatInteger(totalTranslated)} chapters translated`
            : "Every book you download, with its chapters, sources and glossary."
        }
        actions={
          <Button asChild size="lg">
            <Link to="/">
              <Plus />
              Add book
            </Link>
          </Button>
        }
      />

      {novels.length > 0 && (
        <div className="mt-6 flex flex-wrap items-center gap-2">
          <div className="relative min-w-0 flex-1 sm:max-w-sm">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <input
              type="search"
              value={query}
              placeholder="Search books"
              aria-label="Search books"
              className="h-9 w-full rounded-lg border bg-card pl-9 pr-3 text-sm outline-none placeholder:text-muted-foreground focus:border-ring/50"
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <div className="flex rounded-lg border bg-card p-0.5" role="group" aria-label="Sort books">
            {SORTS.map((option) => (
              <button
                key={option.value}
                type="button"
                onClick={() => setSort(option.value)}
                aria-pressed={sort === option.value}
                className={cn(
                  "h-7 rounded-md px-2.5 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground",
                  sort === option.value && "bg-accent text-foreground"
                )}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>
      )}

      {!loaded ? (
        <PageSpinner />
      ) : novels.length === 0 ? (
        <EmptyState
          className="mt-8"
          icon={<Library />}
          title="No books yet"
          description="Paste a book link from a supported site to download its chapters."
          action={
            <Button asChild>
              <Link to="/">Add a book</Link>
            </Button>
          }
        />
      ) : books.length === 0 ? (
        <EmptyState className="mt-8" icon={<Search />} title="No books match your search" />
      ) : (
        <div className="mt-6 grid grid-cols-[repeat(auto-fill,minmax(140px,1fr))] gap-x-4 gap-y-6 sm:grid-cols-[repeat(auto-fill,minmax(160px,1fr))]">
          {books.map((name) => (
            <BookCard key={name} name={name} metadata={metadataByName[name]} />
          ))}
        </div>
      )}
    </Page>
  );
}

const BookCard = memo(function BookCard({ name, metadata }: { name: string; metadata?: NovelMetadata }) {
  const title = displayTitle(metadata, name);
  const total = metadata?.chapter_count || 0;
  const translated = metadata?.translated_count || 0;
  const percent = total ? (translated / total) * 100 : 0;
  return (
    <Link
      to={bookPath(name)}
      title={displayDescription(metadata) || undefined}
      className="group grid min-w-0 content-start gap-2 [content-visibility:auto] [contain-intrinsic-size:auto_300px]"
    >
      <div className="relative">
        <BookCover
          url={metadata?.cover_url}
          title={title}
          className="aspect-[2/3] rounded-lg ring-1 ring-border transition-[box-shadow,transform] duration-200 group-hover:-translate-y-0.5 group-hover:shadow-lg group-hover:ring-ring/40"
          iconClassName="size-8"
        />
        {total > 0 && (
          <div className="absolute inset-x-0 bottom-0 h-1 overflow-hidden rounded-b-lg bg-black/40">
            <div className="h-full bg-success" style={{ width: `${percent}%` }} />
          </div>
        )}
      </div>
      <div className="grid min-w-0 gap-0.5 px-0.5">
        <div className="line-clamp-2 text-sm font-medium leading-snug [overflow-wrap:anywhere]">{title}</div>
        <div className="truncate text-xs text-muted-foreground">
          {formatInteger(translated)}/{formatInteger(total)} translated
          {metadata?.source_url ? ` · ${sourceHost(metadata.source_url)}` : ""}
        </div>
      </div>
    </Link>
  );
});
