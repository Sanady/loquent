/**
 * The resolved appearance, lifted out of the App shell into React context: the theme id the
 * page shows, its scheme, the prefs in effect and the computed token values. The shell fills it
 * after applying the prefs to the page, so the tokens are read from the applied styles.
 */
import { createContext, useContext } from "react";
import type { Prefs } from "./api/client";

export interface ThemeState {
  id: string;
  scheme: "light" | "dark";
  /** The prefs shown (null with none, on the login screen, or in safe mode). */
  prefs: Prefs | null;
  /** The computed `--lq-*` values, by contract token name. */
  tokens: Readonly<Record<string, string>>;
}

export const ThemeContext = createContext<ThemeState>({ id: "graphite", scheme: "light", prefs: null, tokens: {} });

export function useThemeInfo(): ThemeState {
  return useContext(ThemeContext);
}
