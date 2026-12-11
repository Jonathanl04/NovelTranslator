import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useState } from "react";
import { Navigate, Outlet, Route, Routes, useLocation, useSearchParams } from "react-router-dom";
import { Languages, Menu } from "lucide-react";
import { AppSidebar } from "@/components/AppSidebar";
import { PageSpinner } from "@/components/Page";
import { Button } from "@/components/ui/button";
import { bookPath, getStoredNovel, readPath, storeNovel } from "@/appUtils";
import { cn } from "@/lib/utils";
import { BookPage } from "@/pages/BookPage";
import { BrowserPage } from "@/pages/BrowserPage";
import { HomePage } from "@/pages/HomePage";
import { LibraryPage } from "@/pages/LibraryPage";
import { ReaderPage } from "@/pages/ReaderPage";
import { BookProvider } from "@/state/book";
import { LibraryProvider, useLibraryContext } from "@/state/library";
import { OpenNavContext } from "@/state/nav";
import { RevisionProvider } from "@/state/revision";
import { StatusProvider } from "@/state/status";

const SettingsScreen = lazy(() => import("@/pages/SettingsPage").then((module) => ({ default: module.SettingsScreen })));

const SIDEBAR_STORAGE_KEY = "novel-translator:sidebar-collapsed";

export function App() {
  return (
    <StatusProvider>
      <RevisionProvider>
      <LibraryProvider>
        <Routes>
          <Route element={<Shell />}>
            <Route index element={<HomePage />} />
            <Route path="books" element={<LibraryPage />} />
            <Route path="book" element={<BookPage />} />
            <Route path="read" element={<ReaderPage />} />
            <Route path="browser" element={<BrowserPage />} />
            <Route path="settings" element={<SettingsScreen />} />
            <Route path="translate" element={<LegacyTranslateRedirect />} />
            <Route path="glossary" element={<LegacyGlossaryRedirect />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </LibraryProvider>
      </RevisionProvider>
    </StatusProvider>
  );
}

function routeBookFrom(pathname: string, searchParams: URLSearchParams) {
  return pathname === "/book" || pathname === "/read" ? searchParams.get("book") || "" : "";
}

function Shell() {
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const { dismissLoadError, loaded, loadError, novels, reload } = useLibraryContext();
  const routeBook = routeBookFrom(location.pathname, searchParams);
  const [currentBook, setCurrentBook] = useState(() => routeBook || getStoredNovel());
  const [darkMode, setDarkMode] = useState(() => document.documentElement.classList.contains("dark"));
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem(SIDEBAR_STORAGE_KEY) === "1");
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    if (routeBook && routeBook !== currentBook) setCurrentBook(routeBook);
  }, [currentBook, routeBook]);

  // Drop a remembered book that has since been deleted.
  useEffect(() => {
    if (loaded && novels.length > 0 && currentBook && !routeBook && !novels.includes(currentBook)) setCurrentBook("");
  }, [currentBook, loaded, novels, routeBook]);

  useEffect(() => storeNovel(currentBook), [currentBook]);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", darkMode);
    localStorage.setItem("theme", darkMode ? "dark" : "light");
  }, [darkMode]);

  useEffect(() => {
    localStorage.setItem(SIDEBAR_STORAGE_KEY, collapsed ? "1" : "0");
  }, [collapsed]);

  useEffect(() => {
    const previous = window.history.scrollRestoration;
    window.history.scrollRestoration = "manual";
    return () => {
      window.history.scrollRestoration = previous;
    };
  }, []);

  // New pages start at the top; the reader restores its own position and
  // switching tabs within a book keeps the current one.
  useLayoutEffect(() => {
    if (location.pathname !== "/read") window.scrollTo(0, 0);
  }, [location.pathname, routeBook]);

  useEffect(() => setMobileOpen(false), [location.pathname, location.search]);

  const openNav = useCallback(() => setMobileOpen(true), []);
  const isReader = location.pathname === "/read";

  return (
    <BookProvider novel={currentBook}>
      <OpenNavContext.Provider value={openNav}>
        <AppSidebar
          collapsed={collapsed}
          mobileOpen={mobileOpen}
          darkMode={darkMode}
          onToggleCollapsed={() => setCollapsed((current) => !current)}
          onCloseMobile={() => setMobileOpen(false)}
          onToggleTheme={() => setDarkMode((current) => !current)}
        />
        <div className={cn("min-h-dvh transition-[padding] duration-200 ease-out", collapsed ? "md:pl-14" : "md:pl-64")}>
          {!isReader && (
            <header className="sticky top-0 z-30 flex h-12 items-center gap-2 border-b bg-background/85 px-2 backdrop-blur-md md:hidden">
              <Button type="button" variant="ghost" size="icon" onClick={openNav} aria-label="Open menu">
                <Menu />
              </Button>
              <Languages className="size-4 text-muted-foreground" />
              <span className="text-sm font-semibold">Novel Translator</span>
            </header>
          )}
          {loadError && (
            <div role="alert" className="m-3 flex flex-wrap items-center gap-3 rounded-lg border border-destructive bg-card p-3 text-sm">
              <p className="min-w-0 flex-1 whitespace-pre-wrap break-words text-destructive">{loadError}</p>
              <Button type="button" variant="outline" size="sm" onClick={reload}>Retry loading</Button>
              <Button type="button" variant="ghost" size="sm" onClick={dismissLoadError}>Dismiss</Button>
            </div>
          )}
          <main className="min-w-0">
            <Suspense fallback={<PageSpinner />}>
              <Outlet />
            </Suspense>
          </main>
        </div>
      </OpenNavContext.Provider>
    </BookProvider>
  );
}

function LegacyTranslateRedirect() {
  const [searchParams] = useSearchParams();
  const book = searchParams.get("book");
  if (!book) return <Navigate to="/books" replace />;
  return <Navigate to={readPath(book, searchParams.get("chapter") || undefined)} replace />;
}

function LegacyGlossaryRedirect() {
  const [searchParams] = useSearchParams();
  const book = searchParams.get("book") || getStoredNovel();
  return <Navigate to={book ? bookPath(book, "glossary") : "/books"} replace />;
}
