/**
 * User CSS checks, the client copy of loquent/prefs.py (Ruling Q22). The server already
 * refuses this CSS; the client refuses to apply it too (from the cache, a live preview or
 * anywhere else), as defence in depth. Both sides read src/state/user-css-cases.json in tests.
 *
 * `@import` and `@layer` are refused because either can put rules into the `lq.lock` cascade
 * layer and beat `lock_tokens`; `</style` is refused as defence in depth. The scan follows the
 * CSS Syntax 3 tokenizer far enough to find at-keywords as a browser reads them: escapes are
 * decoded (`@\69mport` is `@import`), and comments, strings and url() contents are skipped, so a
 * commented-out `@import` is allowed and a `/*` inside a string can't hide a real `@layer`.
 */

export const FORBIDDEN_AT_RULES: readonly string[] = ["import", "layer"];

const STYLE_CLOSE = /<\/style/i;
const isHex = (c: string) => /^[0-9a-fA-F]$/.test(c);
const isDigit = (c: string) => c >= "0" && c <= "9" && c.length === 1;
const isWs = (c: string) => c === " " || c === "\t" || c === "\n";
const isNameStart = (c: string) => c !== "" && (/^[A-Za-z_]$/.test(c) || c.charCodeAt(0) >= 0x80);
const isNameChar = (c: string) => isNameStart(c) || isDigit(c) || c === "-";
const isNonPrintable = (c: string) => {
  const o = c.charCodeAt(0);
  return o <= 0x08 || o === 0x0b || (o >= 0x0e && o <= 0x1f) || o === 0x7f;
};
const asciiLower = (s: string) => s.replace(/[A-Z]/g, (c) => c.toLowerCase());

/** The decoded, ASCII-lowercased names of every at-keyword token in `css`. */
export function atKeywords(css: string): string[] {
  const s = css.replace(/\r\n?|\f/g, "\n").replace(/\0/g, "�");
  const n = s.length;
  let i = 0;
  const out: string[] = [];
  const peek = (k = 0) => (i + k < n ? s[i + k] : "");
  const validEscape = (k = 0) => peek(k) === "\\" && peek(k + 1) !== "" && peek(k + 1) !== "\n";
  const startsIdent = (k = 0) => {
    const c1 = peek(k);
    const c2 = peek(k + 1);
    if (c1 === "-") return isNameStart(c2) || c2 === "-" || validEscape(k + 1);
    if (c1 === "\\") return validEscape(k);
    return isNameStart(c1);
  };
  const startsNumber = (k = 0) => {
    const [c1, c2, c3] = [peek(k), peek(k + 1), peek(k + 2)];
    if (c1 === "+" || c1 === "-") return isDigit(c2) || (c2 === "." && isDigit(c3));
    if (c1 === ".") return isDigit(c2);
    return isDigit(c1);
  };
  /** An escape, the backslash already consumed. */
  const escape = (): string => {
    const c = peek();
    if (c === "") return "�";
    if (isHex(c)) {
      let digits = "";
      while (digits.length < 6 && isHex(peek())) digits += s[i++];
      if (isWs(peek())) i++;
      const cp = parseInt(digits, 16);
      return cp === 0 || (cp >= 0xd800 && cp <= 0xdfff) || cp > 0x10ffff ? "�" : String.fromCodePoint(cp);
    }
    i++;
    return c;
  };
  const name = (): string => {
    let r = "";
    for (;;) {
      const c = peek();
      if (isNameChar(c)) {
        r += c;
        i++;
      } else if (validEscape()) {
        i++;
        r += escape();
      } else return r;
    }
  };
  const string = (quote: string) => {
    for (;;) {
      const c = peek();
      if (c === "") return;
      i++;
      if (c === quote) return;
      if (c === "\n") {
        i--; // a bad string: the newline is whitespace again
        return;
      }
      if (c === "\\") {
        if (peek() === "") return;
        if (peek() === "\n") i++;
        else escape();
      }
    }
  };
  const badUrlRemnants = () => {
    for (;;) {
      const c = peek();
      if (c === "" || c === ")") {
        if (c) i++;
        return;
      }
      if (validEscape()) {
        i++;
        escape();
      } else i++;
    }
  };
  const url = () => {
    while (isWs(peek())) i++;
    for (;;) {
      const c = peek();
      if (c === "" || c === ")") {
        if (c) i++;
        return;
      }
      if (isWs(c)) {
        while (isWs(peek())) i++;
        if (peek() === "" || peek() === ")") {
          if (peek()) i++;
          return;
        }
        return badUrlRemnants();
      }
      if (c === '"' || c === "'" || c === "(" || isNonPrintable(c)) return badUrlRemnants();
      if (c === "\\") {
        if (!validEscape()) return badUrlRemnants();
        i++;
        escape();
        continue;
      }
      i++;
    }
  };
  const identLike = () => {
    const nm = name();
    if (asciiLower(nm) === "url" && peek() === "(") {
      i++;
      let j = i;
      while (j < n && isWs(s[j])) j++;
      if (s[j] === '"' || s[j] === "'") return; // a function token; the string is read normally
      url();
    } else if (peek() === "(") i++;
  };
  const numeric = () => {
    if (peek() === "+" || peek() === "-") i++;
    while (isDigit(peek())) i++;
    if (peek() === "." && isDigit(peek(1))) {
      i++;
      while (isDigit(peek())) i++;
    }
    if (peek() === "e" || peek() === "E") {
      const k = peek(1) === "+" || peek(1) === "-" ? 2 : 1;
      if (isDigit(peek(k))) {
        i += k;
        while (isDigit(peek())) i++;
      }
    }
    if (startsIdent()) name();
    else if (peek() === "%") i++;
  };

  while (i < n) {
    const c = peek();
    if (c === "/" && peek(1) === "*") {
      const end = s.indexOf("*/", i + 2);
      i = end < 0 ? n : end + 2;
    } else if (c === '"' || c === "'") {
      i++;
      string(c);
    } else if (c === "@") {
      i++;
      if (startsIdent()) out.push(asciiLower(name()));
    } else if (c === "#") {
      i++;
      if (isNameChar(peek()) || validEscape()) name();
    } else if (startsNumber()) numeric();
    else if (c === "-" && peek(1) === "-" && peek(2) === ">") i += 3; // CDC
    else if (c === "<" && s.startsWith("!--", i + 1)) i += 4; // CDO
    else if (startsIdent()) identLike();
    else i++; // whitespace, punctuation, a lone backslash and other delimiters
  }
  return out;
}

/** True when user CSS contains `</style` or an `@import` or `@layer` at-rule. */
export function forbiddenCss(css: string): boolean {
  return STYLE_CLOSE.test(css) || atKeywords(css).some((k) => FORBIDDEN_AT_RULES.includes(k));
}
