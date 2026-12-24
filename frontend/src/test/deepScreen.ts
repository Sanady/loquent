import { buildQueries, queries, type ByRoleOptions, type Matcher } from "@testing-library/react";

/** The page and every shadow root on it: Testing Library's own queries stop at a shadow root. */
const roots = (from: ParentNode = document.body): HTMLElement[] => [from as HTMLElement, ...[...from.querySelectorAll("*")].flatMap((el) => (el.shadowRoot ? roots(el.shadowRoot) : []))];

const none = (_c: Element | null, ...args: unknown[]) => `Nothing found for ${args.map((a) => (a instanceof RegExp ? a : JSON.stringify(a))).join(" ")}`;
const several = (_c: Element | null, ...args: unknown[]) => none(_c, ...args).replace("Nothing", "Several");

function deep<A extends unknown[]>(queryAll: (container: HTMLElement, ...args: A) => HTMLElement[]) {
  const all = (_c: HTMLElement, ...args: A): HTMLElement[] => roots().flatMap((root) => queryAll(root, ...args));
  type On<R> = (container: HTMLElement, ...args: A) => R;
  const built = buildQueries(all, several, none) as unknown as [On<HTMLElement | null>, On<HTMLElement[]>, On<HTMLElement>, unknown, On<Promise<HTMLElement>>];
  const [query, getAll, get, , find] = built;
  const on = document.body;
  return {
    query: (...args: A) => query(on, ...args),
    getAll: (...args: A) => getAll(on, ...args),
    get: (...args: A) => get(on, ...args),
    find: (...args: A) => find(on, ...args),
  };
}
const role = deep<[string, ByRoleOptions?]>(queries.queryAllByRole);
const text = deep<[Matcher]>(queries.queryAllByText);
const label = deep<[Matcher]>(queries.queryAllByLabelText);

/** As Testing Library's `screen`, also inside the shadow roots of the MCP cards. */
export const screen = {
  getByRole: role.get,
  getAllByRole: role.getAll,
  queryByRole: role.query,
  findByRole: role.find,
  getByText: text.get,
  queryByText: text.query,
  findByText: text.find,
  getByLabelText: label.get,
};

/** The focused element, also inside a shadow root. */
export function deepActive(): Element | null {
  let a = document.activeElement;
  while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
  return a;
}
