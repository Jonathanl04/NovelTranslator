import { memo, useState } from "react";
import { BookOpen } from "lucide-react";
import { cn } from "@/lib/utils";

export const BookCover = memo(function BookCover({
  url,
  title,
  className,
  iconClassName,
}: {
  url: string | null | undefined;
  title: string;
  className?: string;
  iconClassName?: string;
}) {
  const [failedUrl, setFailedUrl] = useState("");
  const showImage = Boolean(url) && failedUrl !== url;
  return (
    <div className={cn("relative overflow-hidden bg-muted", className)}>
      {showImage ? (
        <img
          src={url!}
          alt={`${title} cover`}
          loading="lazy"
          decoding="async"
          className="size-full object-cover"
          onError={() => setFailedUrl(url!)}
        />
      ) : (
        <div className="grid size-full place-items-center bg-gradient-to-br from-muted to-accent text-muted-foreground">
          <BookOpen className={cn("size-6", iconClassName)} />
        </div>
      )}
    </div>
  );
});
