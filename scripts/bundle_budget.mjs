#!/usr/bin/env node
// Report the UI bundle sizes after `vite build` and enforce the budget.
//
// Reads the build in src/loquent/server/static (frontend/vite.config.ts outDir) and its Vite
// manifest (.vite/manifest.json), then reports:
//   - initial JS: the entry chunk plus every chunk it imports statically (what the browser
//     must download before the UI can render), gzip-compressed
//   - initial CSS: the CSS those chunks pull in, gzip-compressed
//   - each theme's fonts: the woff2 files its font stylesheets declare (from the mapping in
//     frontend/src/theme-fonts.json, which fonts.ts loads), raw bytes (woff2 is compressed):
//     the faces for Latin text, which the budget counts, and all subsets
//   - lazy chunks: everything else, for information
// It also checks that KaTeX and highlight.js stay out of the initial JS (Markdown loads them
// on demand).
//
// Fails (exit 1) when initial JS is over 300 KB gzip, when a theme's fonts for Latin text are
// over 250 KB, or when KaTeX or highlight.js is in the initial JS.
// KB here is 1024 bytes.
//
// Usage: npm --prefix frontend run build && node scripts/bundle_budget.mjs
//        (or `npm run budget` in frontend/)

import { existsSync, readFileSync, statSync } from "node:fs";
import { dirname, join, posix, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const KB = 1024;
const INITIAL_JS_BUDGET = 300 * KB;
const THEME_FONTS_BUDGET = 250 * KB;

// Strings found only in the libraries' own code: their presence in the initial JS means the
// library was bundled into it. Our own code must never contain them.
const LAZY_LIBRARIES = [
  { name: "KaTeX", marker: "KaTeX parse error" },
  { name: "highlight.js", marker: "did you forget to load/include a language module" },
];

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const staticDir = join(root, "src", "loquent", "server", "static");
const manifestPath = join(staticDir, ".vite", "manifest.json");
const themeFontsPath = join(root, "frontend", "src", "theme-fonts.json");

const errors = [];

function fail(message) {
  console.error(`bundle budget: ${message}`);
  process.exit(1);
}

function kb(bytes) {
  return `${(bytes / KB).toFixed(1)} KB`;
}

function readAsset(file) {
  const path = join(staticDir, file);
  if (!existsSync(path)) fail(`${file} is in the manifest but not in ${staticDir}; rebuild`);
  return readFileSync(path);
}

function gzipSize(buf) {
  return gzipSync(buf, { level: 9 }).length;
}

if (!existsSync(manifestPath)) {
  fail(`no ${manifestPath}; run \`npm --prefix frontend run build\` first (build.manifest must be on)`);
}
const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));

// --- initial JS and CSS: the entry and its static imports, transitively ---------------------
const entries = Object.entries(manifest).filter(([, chunk]) => chunk.isEntry);
if (entries.length !== 1) fail(`expected one entry chunk in the manifest, found ${entries.length}`);
const initial = new Set();
const pending = [entries[0][0]];
while (pending.length) {
  const key = pending.pop();
  if (initial.has(key)) continue;
  const chunk = manifest[key];
  if (!chunk) fail(`manifest names ${key} as an import but has no entry for it`);
  initial.add(key);
  pending.push(...(chunk.imports ?? []));
}
const initialJsFiles = [...initial].map((k) => manifest[k].file).filter((f) => f.endsWith(".js"));
const initialCssFiles = [...new Set([...initial].flatMap((k) => manifest[k].css ?? []))];

let initialJs = 0;
let initialJsRaw = 0;
const initialJsText = [];
for (const file of initialJsFiles) {
  const buf = readAsset(file);
  initialJsRaw += buf.length;
  initialJs += gzipSize(buf);
  initialJsText.push(buf.toString("utf8"));
}
let initialCss = 0;
for (const file of initialCssFiles) initialCss += gzipSize(readAsset(file));

for (const { name, marker } of LAZY_LIBRARIES) {
  if (initialJsText.some((text) => text.includes(marker))) {
    errors.push(`${name} is in the initial JS; it must load lazily (dynamic import in Markdown)`);
  }
}

// --- lazy JS chunks (information only) -------------------------------------------------------
const lazy = Object.entries(manifest)
  .filter(([key, chunk]) => !initial.has(key) && chunk.file.endsWith(".js"))
  .map(([key, chunk]) => ({ key, file: chunk.file, gzip: gzipSize(readAsset(chunk.file)), css: chunk.css ?? [] }));

// --- fonts per theme -------------------------------------------------------------------------
// Each font stylesheet declares one @font-face per subset, with a unicode-range, and a browser
// fetches a face only when the page has characters in its range. The budget counts the faces
// a theme needs for Latin text (those whose range covers U+0041, "A"); the faces for the rest
// (latin-ext) are reported as well, since a page with such characters fetches them too.
const themeFonts = JSON.parse(readFileSync(themeFontsPath, "utf8"));
const LATIN_A = 0x41;

function coversLatin(range) {
  if (!range) return true; // no unicode-range: the face applies to every character
  return range.split(",").some((token) => {
    const m = /^\s*U\+([0-9A-F?]+)(?:-([0-9A-F]+))?\s*$/i.exec(token);
    if (!m) return false;
    const lo = parseInt(m[1].replaceAll("?", "0"), 16);
    const hi = parseInt(m[2] ?? m[1].replaceAll("?", "F"), 16);
    return lo <= LATIN_A && LATIN_A <= hi;
  });
}

const fontFaces = new Map(); // font id -> [{file, bytes, latin}]
function facesOfFont(font) {
  if (fontFaces.has(font)) return fontFaces.get(font);
  const source = `src/fonts/${font}.css`; // fonts.ts: FONT_LOADERS imports ./fonts/<id>.css
  const chunk = manifest[source];
  if (!chunk) fail(`theme-fonts.json names font "${font}", but the manifest has no ${source}`);
  const css = readAsset(chunk.file).toString("utf8");
  const faces = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)].flatMap(([, body]) => {
    const urls = [...body.matchAll(/url\(\s*["']?([^"')]+?\.woff2)["']?\s*\)/g)].map((m) => m[1]);
    const range = /unicode-range\s*:\s*([^;}]+)/i.exec(body)?.[1];
    return urls.map((url) => {
      // URLs in a built stylesheet are relative to that stylesheet.
      const file = posix.normalize(posix.join(posix.dirname(chunk.file), url));
      return { file, bytes: statSync(join(staticDir, file)).size, latin: coversLatin(range) };
    });
  });
  if (faces.length === 0) fail(`${chunk.file} (${source}) declares no woff2 file`);
  if (!faces.some((f) => f.latin)) fail(`${chunk.file} (${source}) has no face for Latin text`);
  fontFaces.set(font, faces);
  return faces;
}
const themes = Object.entries(themeFonts).map(([theme, fonts]) => {
  const files = new Map();
  for (const font of fonts) for (const f of facesOfFont(font)) files.set(f.file, f);
  const all = [...files.values()];
  const sum = (list) => list.reduce((a, f) => a + f.bytes, 0);
  const latin = all.filter((f) => f.latin);
  return { theme, fonts, bytes: sum(latin), count: latin.length, allBytes: sum(all), allCount: all.length };
});
if (themes.length === 0) fail(`${themeFontsPath} names no theme`);

// --- report ------------------------------------------------------------------------------------
const ok = (value, budget) => (value > budget ? "OVER" : "ok");
console.log("Loquent UI bundle (KB = 1024 bytes; JS and CSS gzip level 9, fonts raw woff2)");
console.log("");
console.log(
  `initial JS   ${kb(initialJs).padStart(10)} gzip  (${kb(initialJsRaw)} raw, ${initialJsFiles.length} file(s))  budget ${kb(INITIAL_JS_BUDGET)}  ${ok(initialJs, INITIAL_JS_BUDGET)}`,
);
console.log(`initial CSS  ${kb(initialCss).padStart(10)} gzip  (${initialCssFiles.length} file(s))`);
console.log("");
console.log(`fonts per theme, for Latin text (budget ${kb(THEME_FONTS_BUDGET)} each); all subsets in brackets:`);
for (const t of themes) {
  console.log(
    `  ${t.theme.padEnd(14)} ${kb(t.bytes).padStart(10)}  ${t.count} woff2  [${kb(t.allBytes)}, ${t.allCount} woff2]  (${t.fonts.join(", ")})  ${ok(t.bytes, THEME_FONTS_BUDGET)}`,
  );
}
if (lazy.length) {
  console.log("");
  console.log("lazy JS chunks:");
  for (const c of lazy.sort((a, b) => b.gzip - a.gzip)) {
    console.log(`  ${c.file.padEnd(40)} ${kb(c.gzip).padStart(10)} gzip${c.css.length ? `  + ${c.css.join(", ")}` : ""}`);
  }
}

if (initialJs > INITIAL_JS_BUDGET) {
  errors.push(
    `initial JS is ${kb(initialJs)} gzip (${initialJs} bytes), over the ${kb(INITIAL_JS_BUDGET)} budget (${INITIAL_JS_BUDGET} bytes). ` +
      "Move code behind a dynamic import() or drop a dependency.",
  );
}
for (const t of themes) {
  if (t.bytes > THEME_FONTS_BUDGET) {
    errors.push(
      `theme "${t.theme}" needs ${kb(t.bytes)} of fonts for Latin text (${t.bytes} bytes), over the ${kb(THEME_FONTS_BUDGET)} budget (${THEME_FONTS_BUDGET} bytes). ` +
        "Subset the fonts or load fewer faces (frontend/src/theme-fonts.json).",
    );
  }
}
if (errors.length) {
  console.error("");
  for (const e of errors) console.error(`bundle budget FAILED: ${e}`);
  process.exit(1);
}
console.log("");
console.log("bundle budget ok");
