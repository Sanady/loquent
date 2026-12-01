import type { ThemeId } from "./themes";
import themeFonts from "./theme-fonts.json";

/**
 * Self-hosted theme fonts (SIL OFL; the page CSP is default-src 'self', so no Google Fonts).
 * Each font is its own dynamic import so Vite emits a separate CSS chunk and woff2 assets;
 * a theme only downloads the fonts it uses. The CSS files declare the latin and latin-ext
 * subsets only, and `font-display: swap` keeps text visible while a face loads.
 */
export type FontId = "inter" | "newsreader" | "geist" | "jetbrains-mono";

/** Font id -> its CSS, src/fonts/<id>.css (scripts/bundle_budget.mjs relies on that path). */
export const FONT_LOADERS: Record<FontId, () => Promise<unknown>> = {
  inter: () => import("./fonts/inter.css"),
  newsreader: () => import("./fonts/newsreader.css"),
  geist: () => import("./fonts/geist.css"),
  "jetbrains-mono": () => import("./fonts/jetbrains-mono.css"),
};

/**
 * The fonts each theme loads. Kept as JSON so scripts/bundle_budget.mjs can total each theme's
 * font bytes from the same mapping; fonts.test.ts checks it names every theme and known fonts.
 */
export const THEME_FONTS = themeFonts as Record<ThemeId, readonly FontId[]>;

const loading = new Map<FontId, Promise<unknown>>();

function loadFont(font: FontId): Promise<unknown> {
  let p = loading.get(font);
  if (!p) {
    p = FONT_LOADERS[font]().catch((err) => {
      loading.delete(font); // allow a retry after a transient network failure
      throw err;
    });
    loading.set(font, p);
  }
  return p;
}

/** Loads the font CSS (and, on use, the woff2 files) for a theme; memoised per font. */
export async function loadThemeFonts(theme: ThemeId): Promise<void> {
  await Promise.all(THEME_FONTS[theme].map(loadFont));
}
