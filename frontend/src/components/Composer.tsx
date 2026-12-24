import { useEffect, useLayoutEffect, useRef, useState, type ClipboardEvent, type FormEvent, type KeyboardEvent } from "react";
import { useApp, useAppStore } from "../storeContext";
import { formatSize } from "./AttachmentChip";
import { IconFile, IconPaperclip, IconSend, IconStop, IconX } from "./icons";
import { part } from "../parts";

const MAX_ROWS_PX = 220;

/** The MIME type the server checks: the browser sends unknown types as application/octet-stream. */
function mimeOf(f: File): string {
  return (f.type || "application/octet-stream").split(";", 1)[0].trim().toLowerCase();
}

/** On touch devices, focusing the box pops the on-screen keyboard over the conversation. */
function coarsePointer(): boolean {
  try {
    return typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse)").matches;
  } catch {
    return false; // assume a fine pointer
  }
}

function names(list: string[]): string {
  return `${list.join(", ")} ${list.length > 1 ? "are" : "is"}`;
}

export function Composer() {
  const store = useAppStore();
  const starting = useApp((s) => s.starting);
  const running = useApp((s) => s.view.run === "running");
  // The store refuses a send while busy (e.g. the last run's stream is still closing).
  const locked = useApp((s) => s.busy);
  const attachments = useApp((s) => s.config?.attachments ?? false);
  const maxMb = useApp((s) => s.config?.max_upload_mb ?? 0);
  const allowedTypes = useApp((s) => s.config?.allowed_upload_types);
  const threadId = useApp((s) => s.currentThreadId);

  const [text, setText] = useState(() => store.getState().heldDraft().text);
  const [files, setFiles] = useState(() => store.getState().heldDraft().files);
  const [fileError, setFileError] = useState<string | null>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const fileRef = useRef<HTMLInputElement>(null);

  // The store knows the draft: another composer goes on with it (a plugin wraps this one, or the
  // session ended and the same user signs in again), and leaving the page keeps the text.
  useLayoutEffect(() => store.getState().noteDraft(text, files), [store, text, files]);
  const kept = useApp((s) => s.restoredDraft);
  useLayoutEffect(() => {
    if (kept === null) return;
    setText((t) => (t === kept.over ? kept.text : t));
    setFiles((f) => (f.length === 0 ? kept.files : f));
    store.setState({ restoredDraft: null });
  }, [kept, store]);

  // The accent focus ring shows only when the box was reached from the keyboard. Text fields
  // match :focus-visible on every focus (click and the automatic focus included), so CSS alone
  // can't tell; track the last input modality instead.
  const keyboard = useRef(false);
  const [kbdFocus, setKbdFocus] = useState(false);
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Tab") keyboard.current = true;
    };
    // A click (even inside the focused box) means the pointer is in use: drop the ring.
    const onPointer = () => {
      keyboard.current = false;
      setKbdFocus(false);
    };
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", onPointer, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("pointerdown", onPointer, true);
    };
  }, []);

  const busy = starting || running;
  const hasContent = text.trim() !== "" || files.length > 0;
  const canSubmit = !busy && !locked && hasContent;

  // Grow with the content up to a cap, then scroll.
  useLayoutEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_ROWS_PX)}px`;
  }, [text]);

  // Focus the box when the conversation changes (new chat, thread opened), except on touch
  // devices.
  useEffect(() => {
    if (!coarsePointer()) boxRef.current?.focus({ preventScroll: true });
  }, [threadId]);

  // One button is both Stop and Send, so it keeps the focus when it changes. It never submits
  // the form by itself: the browser does that after the click was handled, and by then a click
  // on Stop may have made it Send. A press counts for what the button was when it began.
  const buttonRef = useRef<HTMLButtonElement>(null);
  const role = busy ? "stop" : "send";
  const pressed = useRef<typeof role | null>(null);
  // Let go elsewhere, it is over without a click. A finger's events go to the button wherever it
  // is, and it may slip a little and still tap.
  useEffect(() => {
    const onEnd = (e: PointerEvent) => {
      const at = buttonRef.current?.getBoundingClientRect();
      const slip = e.pointerType === "touch" ? 16 : 0;
      const over =
        at && e.clientX >= at.left - slip && e.clientX <= at.right + slip && e.clientY >= at.top - slip && e.clientY <= at.bottom + slip;
      if (e.type === "pointercancel" || !over || !e.composedPath().includes(buttonRef.current!)) pressed.current = null;
    };
    window.addEventListener("pointerup", onEnd, true);
    window.addEventListener("pointercancel", onEnd, true);
    return () => {
      window.removeEventListener("pointerup", onEnd, true);
      window.removeEventListener("pointercancel", onEnd, true);
    };
  }, []);
  const onButtonClick = () => {
    const on = pressed.current ?? role; // null: a click without a press (assistive technology)
    pressed.current = null;
    if (on !== role) return;
    if (role === "stop") void store.getState().stop();
    else submit();
  };
  const onButtonKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    if (!e.repeat) pressed.current = role;
    else if (e.key === "Enter") e.preventDefault(); // held down, it would click again and again
  };
  // Send is often disabled once a reply is over, and would lose the focus: the box takes it.
  useLayoutEffect(() => {
    const button = buttonRef.current;
    if (busy || !button || document.activeElement !== button) return;
    if (!coarsePointer() || button.matches(":focus-visible")) boxRef.current?.focus({ preventScroll: true });
  }, [busy]);

  const submit = () => {
    if (!canSubmit) return;
    // Keep the draft until the store reports the send was accepted (starting flips true).
    const draftText = text;
    const draftFiles = files;
    const { epoch } = store.getState();
    let cleared = false;
    const unsub = store.subscribe((s, prev) => {
      if (!cleared && s.starting && !prev.starting) {
        cleared = true;
        unsub();
        setText("");
        setFiles([]);
        setFileError(null);
      }
    });
    void store
      .getState()
      .send(text, files)
      .catch(() => false)
      .then((sent) => {
        // Accepted, then not sent after all (an upload or the start failed, or Stop): give the
        // draft back unless the user has started a new one meanwhile.
        if (sent || !cleared) return;
        const back = store.getState().giveBackDraft({ text: draftText, files: draftFiles, epoch, gone: !mounted.current });
        if (!mounted.current) return;
        if (!back) setText((t) => (t === "" ? draftText : t));
        setFiles((f) => (f.length === 0 ? draftFiles : f));
      })
      .finally(unsub);
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    submit();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== "Enter" || e.shiftKey) return;
    // Never send while an IME is composing (Enter confirms the composition there).
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    if (!e.repeat) submit(); // held down since it was pressed on Stop, it must not send
  };

  const addFiles = (list: Iterable<File>) => {
    const allowed = allowedTypes ? new Set(allowedTypes.map((t) => t.toLowerCase())) : null;
    const ok: File[] = [];
    const tooBig: string[] = [];
    const badType: string[] = [];
    for (const f of list) {
      if (allowed && !allowed.has(mimeOf(f))) badType.push(f.name);
      else if (maxMb > 0 && f.size > maxMb * 1024 * 1024) tooBig.push(f.name);
      else ok.push(f);
    }
    const notes: string[] = [];
    if (badType.length) notes.push(`${names(badType)} not a supported file type.`);
    if (tooBig.length) notes.push(`${names(tooBig)} larger than ${maxMb} MB.`);
    setFileError(notes.length ? notes.join(" ") : null);
    if (ok.length) setFiles((prev) => [...prev, ...ok]);
  };

  const onPaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    if (!attachments) return;
    const pasted = Array.from(e.clipboardData?.files ?? []);
    if (pasted.length) {
      e.preventDefault();
      addFiles(pasted);
    }
  };

  return (
    <form className="lq-composer" aria-label="Message" onSubmit={onSubmit}>
      <div className={`lq-composer-box${kbdFocus ? " is-kbd-focus" : ""}`} {...part("composer")}>
        {files.length > 0 && (
          <ul className="lq-pending" aria-label="Files to send">
            {files.map((f, i) => (
              <li key={`${f.name}-${i}`} className="lq-chip lq-chip-static">
                <span className="lq-chip-thumb">
                  <IconFile />
                </span>
                <span className="lq-chip-name">{f.name}</span>
                <span className="lq-chip-size">{formatSize(f.size)}</span>
                <button
                  type="button"
                  className="lq-chip-remove"
                  aria-label={`Remove ${f.name}`}
                  onClick={() => setFiles((prev) => prev.filter((_, n) => n !== i))}
                >
                  <IconX />
                </button>
              </li>
            ))}
          </ul>
        )}
        <textarea
          ref={boxRef}
          className="lq-input"
          {...part("composer-input")}
          rows={1}
          aria-label="Message"
          placeholder="Send a message"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
          onFocus={() => setKbdFocus(keyboard.current)}
          onBlur={() => setKbdFocus(false)}
        />
        <div className="lq-composer-bar">
          {attachments && (
            <>
              <input
                ref={fileRef}
                type="file"
                multiple
                accept={allowedTypes?.join(",")}
                hidden
                tabIndex={-1}
                onChange={(e) => {
                  addFiles(Array.from(e.target.files ?? []));
                  e.target.value = "";
                }}
              />
              <button type="button" className="lq-icon-btn" {...part("composer-attach")} aria-label="Attach files" title="Attach files" onClick={() => fileRef.current?.click()}>
                <IconPaperclip />
              </button>
            </>
          )}
          <span className="lq-composer-hint" aria-hidden="true">
            Enter to send · Shift+Enter for a new line
          </span>
          <button
            ref={buttonRef}
            type="button"
            className={`lq-send${busy ? " is-stop" : ""}`}
            {...part("composer-send", busy ? { state: "running" } : undefined)}
            aria-label={busy ? "Stop response" : "Send message"}
            title={busy ? "Stop" : "Send"}
            disabled={!busy && !canSubmit}
            onPointerDown={() => (pressed.current = role)}
            onKeyDown={onButtonKeyDown}
            onClick={onButtonClick}
          >
            {busy ? <IconStop /> : <IconSend />}
          </button>
        </div>
      </div>
      {fileError && (
        <p className="lq-composer-error" role="alert">
          {fileError}
        </p>
      )}
    </form>
  );
}
