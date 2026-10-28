import { useState } from "react";
import { Link } from "react-router-dom";
import { Globe, LogOut } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { QidianAuthState } from "@/types";

export function QidianLoginPanel({
  auth,
  onSaveCookies,
  onLogout,
}: {
  auth: QidianAuthState;
  onSaveCookies: (cookieStr: string) => void;
  onLogout: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [cookieStr, setCookieStr] = useState("");

  function handleSave() {
    onSaveCookies(cookieStr.trim());
    setCookieStr("");
    setOpen(false);
  }

  return (
    <div className="grid gap-2 rounded-lg border bg-card px-3 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">Qidian login</span>
        <span
          className={cn(
            "rounded-full px-2 py-0.5 text-xs font-medium",
            auth.logged_in ? "bg-success/15 text-success" : "bg-muted text-muted-foreground"
          )}
        >
          {auth.logged_in ? "Logged in" : "Not logged in"}
        </span>
        <div className="ml-auto flex items-center gap-2">
          {auth.logged_in ? (
            <Button type="button" variant="outline" size="sm" onClick={onLogout}>
              <LogOut />
              Log out
            </Button>
          ) : (
            <>
              <Button type="button" variant="ghost" size="sm" onClick={() => setOpen((v) => !v)}>
                {open ? "Cancel" : "Paste cookies"}
              </Button>
              <Button asChild variant="outline" size="sm">
                <Link to={`/browser?url=${encodeURIComponent("https://www.qidian.com/")}`}>
                  <Globe />
                  Log in with browser
                </Link>
              </Button>
            </>
          )}
        </div>
      </div>
      {open && !auth.logged_in && (
        <div className="grid gap-2">
          <p className="text-xs text-muted-foreground">
            Log in to <strong>qidian.com</strong> in your browser, then open DevTools → Console and run{" "}
            <code className="rounded bg-muted px-1 font-mono">document.cookie</code>. Copy the output and paste it below.
          </p>
          <textarea
            className="min-h-20 w-full rounded-lg border border-input bg-background px-3 py-2 font-mono text-xs outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
            placeholder="ywguid=...; ywkey=...; ..."
            value={cookieStr}
            onChange={(e) => setCookieStr(e.target.value)}
          />
          <Button type="button" size="sm" className="w-fit" disabled={!cookieStr.trim()} onClick={handleSave}>
            Save cookies
          </Button>
        </div>
      )}
    </div>
  );
}
