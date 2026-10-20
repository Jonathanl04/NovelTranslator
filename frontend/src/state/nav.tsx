import { createContext, useContext } from "react";

export const OpenNavContext = createContext<() => void>(() => undefined);

/** Opens the navigation drawer on small screens. */
export function useOpenNav() {
  return useContext(OpenNavContext);
}
