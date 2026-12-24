/**
 * The unsent message, over a sign-in at an MCP server: that leaves the page. The copy is this
 * tab's (sessionStorage) and says whose it is and in which thread it was written. Storage may
 * be blocked or full.
 */
const KEY = "loquent.draft";

export interface Draft {
  user: string | null;
  /** null: a chat that has not started. */
  thread: string | null;
  text: string;
}

/** What leaving the page would lose: attached files, and the text when it can't be saved. */
export interface DraftLoss {
  files: number;
  text: boolean;
}

export function dropDraft(key = KEY): void {
  try {
    sessionStorage.removeItem(key);
  } catch {
    /* blocked: nothing was saved either */
  }
}

/** Save the draft instead of the one before. False if it can't be. */
export function saveDraft(draft: Draft, key = KEY): boolean {
  try {
    sessionStorage.setItem(key, JSON.stringify(draft));
    return true;
  } catch {
    dropDraft(key);
    return false;
  }
}

/** Whether the draft could be saved, without touching one that is. */
export function canSaveDraft(draft: Draft): boolean {
  const probe = `${KEY}.probe`;
  const ok = saveDraft(draft, probe);
  dropDraft(probe);
  return ok;
}

export function readDraft(): Draft | null {
  try {
    const d = JSON.parse(sessionStorage.getItem(KEY) ?? "null") as Draft | null;
    return d && typeof d.text === "string" ? d : null;
  } catch {
    return null;
  }
}

/** In words, for the question before leaving. */
export function lossText({ files, text }: DraftLoss): string {
  const attached = files > 1 ? `${files} files you attached` : "file you attached";
  const what = files === 0 ? "Your unsent message" : text ? `Your unsent message and the ${attached}` : `The ${attached}`;
  return `${what} can’t be kept when you leave this page.`;
}
