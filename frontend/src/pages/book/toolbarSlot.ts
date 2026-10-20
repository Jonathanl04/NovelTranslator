import { createContext } from "react";

/** Element inside the book page's sticky header where a tab can render its toolbar. */
export const BookToolbarSlot = createContext<HTMLElement | null>(null);
