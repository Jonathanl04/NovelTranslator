import { createContext, useContext, type ReactNode } from "react";
import { useLibrary, type Library } from "@/hooks/useLibrary";
import { useStatus } from "@/state/status";

const LibraryContext = createContext<Library | null>(null);

export function LibraryProvider({ children }: { children: ReactNode }) {
  const library = useLibrary(useStatus());
  return <LibraryContext.Provider value={library}>{children}</LibraryContext.Provider>;
}

export function useLibraryContext() {
  const library = useContext(LibraryContext);
  if (!library) throw new Error("useLibraryContext must be used inside LibraryProvider");
  return library;
}
