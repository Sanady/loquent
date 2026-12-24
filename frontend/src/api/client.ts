import type { AgUiEvent, Attachment } from "../state/reducer";
import type { Density, TextSize, ThemePref } from "../theme";
import type { ColorToken, ThemeId } from "../themes";
import { parseSSE } from "./sse";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    /** The detail some errors carry, e.g. `invalid_prefs` -> `css_too_large`. */
    public reason?: string,
  ) {
    super(reason ? `${status} ${code} (${reason})` : `${status} ${code}`);
    this.name = "ApiError";
  }
}

export interface AppConfig {
  app_name: string;
  logo_url: string | null;
  theme: Record<string, string>;
  hide: string[];
  auth: string;
  widgets: boolean;
  attachments: boolean;
  max_upload_mb: number;
  allowed_upload_types: string[];
  /** A theme id, or "system" (the light/dark pair among `themes`). */
  default_theme: ThemeId | "system";
  /** The themes users may pick, in display order. */
  themes: ThemeId[];
  allow_user_css: boolean;
  allow_user_prefs: boolean;
  /** Color tokens users may not change (a locked token also locks its derived tokens). */
  lock_tokens: ColorToken[];
  max_user_css_kb: number;
  /** Plugin module file names (served at `plugins/<file>`), sorted. */
  plugins: string[];
  /** The `<stem>.css` files beside those plugins (served at `plugins/<file>`), sorted. */
  plugin_css: string[];
  /** The widget tools plugins declare (`<stem>.tools.json`), sorted. */
  plugin_widgets: string[];
  /** Whether any MCP server takes the user's own account (the Connections panel). */
  mcp_connections: boolean;
}
/** A user's appearance prefs (GET/PUT api/prefs). Every key is optional: unset is the default. */
export interface Prefs {
  theme?: ThemePref;
  accent?: string;
  text?: TextSize;
  density?: Density;
  css?: string;
}
export interface User {
  id?: string;
  username?: string;
  [k: string]: unknown;
}
export interface ThreadSummary {
  id: string;
  title: string;
  updated_at: string;
}
export type RunStatus = "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
export interface ThreadDetail {
  thread: ThreadSummary & { created_at?: string };
  events: AgUiEvent[];
  last_run: { id: string; status: RunStatus; last_seq: number } | null;
}
export type RunInput =
  | { type: "message"; content: string; attachments: string[] }
  | { type: "tool_result"; tool_call_id: string; answer: unknown }
  | { type: "regenerate" };
export interface RunBody {
  thread_id: string | null;
  input: RunInput;
  page_query: Record<string, string>;
}
export interface RunEvents {
  status: RunStatus;
  events: { seq: number; event: AgUiEvent }[];
}
export interface StreamedEvent {
  seq: number;
  event: AgUiEvent;
}

/** A per-user MCP server and whether the signed-in user's account is connected to it. */
export interface McpConnection {
  server: string;
  title: string;
  status: "connected" | "needs_reconnect" | "not_connected";
}

let csrf = "";
/** The CSRF header value. The server only needs the header present in auth "none" (no token). */
const csrfHeader = () => csrf || "1";

/** The response header naming whose prefs a GET/PUT api/prefs answer holds. */
export const USER_HEADER = "X-Loquent-User";

/** Prefs, with the user the server says they belong to (null when it didn't say). */
export interface OwnedPrefs {
  prefs: Prefs;
  user: string | null;
}

async function prefsRequest(method: "GET" | "PUT" | "DELETE", body?: Prefs): Promise<OwnedPrefs> {
  const headers: Record<string, string> = {};
  const init: RequestInit = { method, headers };
  if (method !== "GET") headers["X-Loquent-CSRF"] = csrfHeader();
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch("api/prefs", init);
  if (!res.ok) throw await toError(res);
  return { prefs: (await res.json()) as Prefs, user: res.headers.get(USER_HEADER) };
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  if (method !== "GET") headers["X-Loquent-CSRF"] = csrfHeader();
  const init: RequestInit = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);
  if (!res.ok) throw await toError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

async function toError(res: Response): Promise<ApiError> {
  let code = "http_error";
  let reason: string | undefined;
  try {
    const j = await res.json();
    if (j && typeof j.error === "string") code = j.error;
    if (j && typeof j.reason === "string") reason = j.reason;
  } catch {
    /* non-JSON error body */
  }
  return new ApiError(res.status, code, reason);
}

const enc = encodeURIComponent;

export const api = {
  config: () => request<AppConfig>("GET", "api/config"),
  async login(username: string, password: string) {
    const r = await request<{ user: User; csrf: string }>("POST", "api/auth/login", { username, password });
    csrf = r.csrf ?? "";
    return r;
  },
  logout: () => request<{ ok: boolean }>("POST", "api/auth/logout"),
  async me() {
    const r = await request<{ user: User; csrf: string }>("GET", "api/auth/me");
    csrf = r.csrf ?? "";
    return r;
  },
  threads: () => request<ThreadSummary[]>("GET", "api/threads"),
  thread: (id: string) => request<ThreadDetail>("GET", `api/threads/${enc(id)}`),
  renameThread: (id: string, title: string) =>
    request<ThreadSummary>("PATCH", `api/threads/${enc(id)}`, { title }),
  deleteThread: (id: string) => request<void>("DELETE", `api/threads/${enc(id)}`),
  runEvents: (id: string, after: number) =>
    request<RunEvents>("GET", `api/runs/${enc(id)}/events?after=${after}`),
  cancel: (id: string) => request<{ ok: boolean }>("POST", `api/runs/${enc(id)}/cancel`),
  async upload(file: File): Promise<Attachment> {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch("api/files", { method: "POST", headers: { "X-Loquent-CSRF": csrfHeader() }, body: form });
    if (!res.ok) throw await toError(res);
    return (await res.json()) as Attachment;
  },
  fileUrl: (id: string) => request<{ url: string }>("GET", `api/files/${enc(id)}/url`),
  mcpConnections: () => request<McpConnection[]>("GET", "api/mcp/connections"),
  /** Start connecting: where to send the browser. It comes back to `returnTo`, a local path. */
  mcpConnect: (server: string, returnTo: string) =>
    request<{ authorize_url: string }>("POST", `api/mcp/${enc(server)}/connect`, { return_to: returnTo }),
  mcpDisconnect: (server: string) => request<void>("DELETE", `api/mcp/${enc(server)}/connection`),
  /** The signed-in user's prefs, filtered by the current settings, and whose they are. */
  getPrefs: () => prefsRequest("GET"),
  /** Replace the prefs (`{}` clears them). A 400 has code `invalid_prefs` and a `reason`. */
  putPrefs: (prefs: Prefs) => prefsRequest("PUT", prefs),
  /** Reset: clear the stored prefs. Not rate-limited, so recovery always works. */
  deletePrefs: () => prefsRequest("DELETE"),

  /** Start a run; yields live SSE events. Throws ApiError on non-2xx. */
  async *startRun(body: RunBody, signal?: AbortSignal): AsyncIterable<StreamedEvent> {
    const res = await fetch("api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream", "X-Loquent-CSRF": csrfHeader() },
      body: JSON.stringify(body),
      signal,
    });
    if (!res.ok) throw await toError(res);
    if (!res.body) throw new Error("empty response body");
    let n = 0;
    for await (const f of parseSSE(res.body)) {
      n = f.id ?? n + 1;
      yield { seq: n, event: f.data as AgUiEvent };
    }
  },
};

export type Api = typeof api;
