import type { Element, Root, RootContent } from "hast";
import { useEffect, useSyncExternalStore } from "react";

/**
 * Math (KaTeX) and code highlighting (highlight.js) for Markdown, loaded on demand.
 *
 * Both libraries are large, so they are not in the main bundle: each is a dynamic import()
 * (./richText/math.ts, ./richText/code.ts), fetched the first time a rendered message needs it.
 * Until then math shows as its TeX source and code as plain text in the same code block, and
 * every mounted Markdown re-renders once the library arrives.
 */
export type RichKind = "math" | "code";

type Transform = typeof import("./richText/math").transform;

const LOADERS: Record<RichKind, () => Promise<{ transform: Transform }>> = {
  math: () => import("./richText/math"),
  code: () => import("./richText/code"),
};

const transforms: Partial<Record<RichKind, Transform>> = {};
const loading = new Map<RichKind, Promise<void>>();
const listeners = new Set<() => void>();
let version = 0;

/** Load a library once; resolves when it is in use. A failed load is logged and not retried. */
export function loadRich(kind: RichKind): Promise<void> {
  let p = loading.get(kind);
  if (!p) {
    p = LOADERS[kind]().then(
      (mod) => {
        transforms[kind] = mod.transform;
        version += 1;
        for (const listener of listeners) listener();
      },
      (err: unknown) => {
        // Math stays TeX source and code stays plain until the page is reloaded.
        console.warn(`[loquent] could not load ${kind === "math" ? "math rendering" : "code highlighting"}`, err);
      },
    );
    loading.set(kind, p);
  }
  return p;
}

/** Which libraries are in use (for tests). */
export function richLoaded(kind: RichKind): boolean {
  return transforms[kind] !== undefined;
}

function classes(el: Element): string[] {
  const cls: unknown = el.properties?.className;
  return Array.isArray(cls) ? cls.map(String) : typeof cls === "string" ? cls.split(" ") : [];
}

/** What in `tree` a library would render: math elements, and `pre > code` with a language. */
function scan(tree: Root, needs: Set<RichKind>): void {
  const visit = (node: Root | RootContent, parent: Element | null) => {
    if (node.type !== "root" && node.type !== "element") return;
    if (node.type === "element") {
      const list = classes(node);
      if (list.some((c) => c === "language-math" || c === "math-inline" || c === "math-display")) {
        needs.add("math");
        return;
      }
      if (node.tagName === "code" && parent?.tagName === "pre" && list.some((c) => c.startsWith("language-") || c.startsWith("lang-"))) {
        needs.add("code");
      }
    }
    for (const child of node.children) visit(child, node.type === "element" ? node : null);
  };
  visit(tree, null);
}

/**
 * The rehype plugin: applies the libraries that have loaded, and records in `needs` the ones
 * this tree still waits for (the Markdown component loads them after the render).
 */
export function rehypeRich(needs: Set<RichKind>) {
  return (tree: Root, file: Parameters<Transform>[1]) => {
    const found = new Set<RichKind>();
    scan(tree, found);
    // KaTeX first: it replaces the math elements, so the highlighter never sees them.
    if (found.has("math")) {
      const math = transforms.math;
      if (math) math(tree, file);
      else needs.add("math");
    }
    if (found.has("code")) {
      const code = transforms.code;
      if (code) code(tree, file);
      else needs.add("code");
    }
  };
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * For a Markdown component: a fresh `needs` set for this render's rehypeRich, and a re-render
 * once a library loads. After the render commits, whatever the tree needed is loaded.
 */
export function useRichText(): Set<RichKind> {
  useSyncExternalStore(subscribe, () => version);
  const needs = new Set<RichKind>();
  useEffect(() => {
    for (const kind of needs) void loadRich(kind);
  });
  return needs;
}
