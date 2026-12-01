/**
 * Loading plugins: their stylesheets, then their modules, one at a time in sorted order. Each
 * module is imported from `plugins/<file>` relative to the document base (so sub-path hosting
 * works) and its default export is called with `lq`. A plugin that fails to import, has no
 * default export function or throws in setup is logged and skipped; the others still load.
 */
import type { Lq } from "./api";
import { USER_CSS_ID } from "../state/appearance";

export type Importer = (url: string) => Promise<unknown>;

/** A native dynamic import, left alone by the bundler. */
const nativeImport: Importer = (url) => import(/* @vite-ignore */ url);

/** The absolute URL of a plugin file, resolved against the document base (`<base href>`). */
export function pluginUrl(file: string, base: string = document.baseURI): string {
  return new URL(`plugins/${encodeURIComponent(file)}`, base).href;
}

const describe = (e: unknown) => (e instanceof Error ? e.message : String(e));

export async function loadPlugins(
  files: readonly string[],
  lq: Lq,
  importer: Importer = nativeImport,
): Promise<{ loaded: string[]; failed: { file: string; error: string }[] }> {
  const loaded: string[] = [];
  const failed: { file: string; error: string }[] = [];
  for (const file of [...files].sort()) {
    try {
      const mod = await importer(pluginUrl(file));
      const setup = (mod as { default?: unknown } | null)?.default;
      if (typeof setup !== "function") throw new TypeError(`plugin ${file} has no default export function`);
      const ret = setup(lq);
      // An async setup is not waited for (it must not hold up the next plugin); a rejection is logged.
      if (ret && typeof (ret as Promise<unknown>).then === "function") {
        (ret as Promise<unknown>).then(undefined, (e) => console.error(`[loquent] plugin ${file} failed`, e));
      }
      loaded.push(file);
    } catch (e) {
      console.error(`[loquent] plugin ${file} failed`, e);
      failed.push({ file, error: describe(e) });
    }
  }
  return { loaded, failed };
}

/**
 * Link each plugin stylesheet (unlayered, like the developer's custom.css). They go after the
 * app and theme CSS and after branding/custom.css (a link in <body>), and before the user's
 * `<style id="lq-user-css">`, which stays the last child of <body> so the user's CSS wins.
 */
export function loadPluginCss(names: readonly string[], doc: Document = document): void {
  const have = new Set(Array.from(doc.querySelectorAll("link[data-lq-plugin-css]"), (l) => l.getAttribute("data-lq-plugin-css")));
  for (const name of names) {
    if (have.has(name)) continue;
    have.add(name);
    const link = doc.createElement("link");
    link.rel = "stylesheet";
    link.href = pluginUrl(name, doc.baseURI);
    link.setAttribute("data-lq-plugin-css", name);
    const user = doc.getElementById(USER_CSS_ID);
    const parent = doc.body ?? doc.documentElement;
    if (user && user.parentNode === parent) parent.insertBefore(link, user);
    else parent.appendChild(link);
  }
}
