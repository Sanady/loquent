/**
 * Unsent messages, over a sign-in at an MCP server: that leaves the page. The copies are this
 * tab's (sessionStorage), one per thread, all of one user. Storage may be blocked or full.
 */
const KEY = "loquent.drafts";

interface Saved {
  user: string | null;
  /** By thread id; "" is a chat that has not started. */
  texts: [thread: string, text: string][];
}

/** What leaving the page would lose: attached files, and the text when it can't be saved. */
export interface DraftLoss {
  files: number;
  text: boolean;
}

export function dropDrafts(key = KEY): void {
  try {
    sessionStorage.removeItem(key);
  } catch {
    /* blocked: nothing was saved either */
  }
}

/** The user's own copies; another user's count for nothing. */
function read(user: string | null): Saved["texts"] {
  try {
    const saved = JSON.parse(sessionStorage.getItem(KEY) ?? "null") as Saved | null;
    if (saved?.user !== user || !Array.isArray(saved.texts)) return [];
    return saved.texts.filter((t) => Array.isArray(t) && typeof t[1] === "string");
  } catch {
    return [];
  }
}

/** Take away what somebody else left in this tab. */
export function dropOthersDrafts(user: string): void {
  if (!read(user).length) dropDrafts();
}

/** Set a thread's copy, or take it out with null. False if that can't be stored. */
function write(user: string | null, thread: string | null, text: string | null, key = KEY): boolean {
  const others = read(user).filter(([t]) => t !== (thread ?? ""));
  const texts = text === null ? others : [...others, [thread ?? "", text]];
  try {
    if (texts.length) sessionStorage.setItem(key, JSON.stringify({ user, texts }));
    else sessionStorage.removeItem(key);
    return true;
  } catch {
    return false;
  }
}

export const readDraft = (user: string | null, thread: string | null): string | null => read(user).find(([t]) => t === (thread ?? ""))?.[1] ?? null;

export function forgetDraft(user: string | null, thread: string | null): void {
  if (readDraft(user, thread) !== null && !write(user, thread, null)) dropDrafts();
}

/** False if it can't be saved: then no older copy is left either. */
export function saveDraft(user: string | null, thread: string | null, text: string): boolean {
  if (write(user, thread, text)) return true;
  forgetDraft(user, thread);
  return false;
}

/** Whether the draft could be saved, without touching what is. */
export function canSaveDraft(user: string | null, thread: string | null, text: string): boolean {
  const probe = `${KEY}.probe`;
  const ok = write(user, thread, text, probe);
  dropDrafts(probe);
  return ok;
}

/** In words, for the question before leaving. */
export function lossText({ files, text }: DraftLoss): string {
  const attached = files > 1 ? `${files} files you attached` : "file you attached";
  const what = files === 0 ? "Your unsent message" : text ? `Your unsent message and the ${attached}` : `The ${attached}`;
  return `${what} can’t be kept when you leave this page.`;
}
