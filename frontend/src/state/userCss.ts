/**
 * User CSS checks, the client copy of loquent/prefs.py (Ruling Q22). The server already
 * refuses this CSS; the client refuses to apply it too (from the cache, a live preview or
 * anywhere else), as defence in depth. Both sides read src/state/user-css-cases.json in tests.
 *
 * `@import` and `@layer` are refused because either can put rules into the `lq.lock` cascade
 * layer, and `@property` because it can register a locked token with a syntax the locked value
 * fails (it then falls back to the user's initial-value): each would beat `lock_tokens`
 * (Rulings Q22, Q27). `</style` and a literal NUL are refused as defence in depth. The scan
 * follows the CSS Syntax 3 tokenizer far enough to find at-keywords as a browser reads them:
 * escapes are decoded (`@\69mport` is `@import`), and comments, strings and url() contents are
 * skipped, so a commented-out `@import` is allowed and a `/*` inside a string can't hide a real
 * `@layer`. Browsers have tokenized slightly differently, so it runs once per variant (Ruling
 * Q26) and refuses CSS that ANY variant reads as a forbidden at-rule: as specified, with
 * `u+<hex>` as a unicode-range token, with the narrow non-ASCII ident set, and with both.
 */

export const FORBIDDEN_AT_RULES: readonly string[] = ["import", "layer", "property"];

export interface ScanVariant {
  /** Read `u+<hex>` as a unicode-range token (older spec, possibly WebKit). */
  unicodeRange?: boolean;
  /** Only the narrow non-ASCII ident code points are name characters (newer spec drafts). */
  narrow?: boolean;
}

export const SCAN_VARIANTS: readonly ScanVariant[] = [{}, { unicodeRange: true }, { narrow: true }, { unicodeRange: true, narrow: true }];

const NARROW_RANGES: readonly [number, number][] = [
  [0xb7, 0xb7],
  [0xc0, 0xd6],
  [0xd8, 0xf6],
  [0xf8, 0x37d],
  [0x37f, 0x1fff],
  [0x200c, 0x200d],
  [0x203f, 0x2040],
  [0x2070, 0x218f],
  [0x2c00, 0x2fef],
  [0x3001, 0xd7ff],
  [0xf900, 0xfdcf],
  [0xfdf0, 0xfffd],
  [0x10000, 0x10ffff],
];
const narrowNonAscii = (c: string) => {
  const o = c.codePointAt(0)!;
  return NARROW_RANGES.some(([lo, hi]) => lo <= o && o <= hi);
};

const STYLE_CLOSE = /<\/style/i;
const isHex = (c: string) => /^[0-9a-fA-F]$/.test(c);
const isDigit = (c: string) => c >= "0" && c <= "9" && c.length === 1;
const isWs = (c: string) => c === " " || c === "\t" || c === "\n";
const isNonPrintable = (c: string) => {
  const o = c.charCodeAt(0);
  return o <= 0x08 || o === 0x0b || (o >= 0x0e && o <= 0x1f) || o === 0x7f;
};
const asciiLower = (s: string) => s.replace(/[A-Z]/g, (c) => c.toLowerCase());

/**
 * The decoded, ASCII-lowercased names of every at-keyword token in `css`, as one tokenizer
 * variant reads it (default: CSS Syntax 3 as specified). Indexed by code point, like Python.
 */
export function atKeywords(css: string, variant: ScanVariant = {}): string[] {
  const s = Array.from(css.replace(/\r\n?|\f/g, "\n").replace(/\0/g, "�"));
  const n = s.length;
  const isNameStart = (c: string) => {
    if (c === "") return false;
    if (c.codePointAt(0)! < 0x80) return /^[A-Za-z_]$/.test(c);
    return variant.narrow ? narrowNonAscii(c) : true;
  };
  const isNameChar = (c: string) => isNameStart(c) || isDigit(c) || c === "-";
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

  const startsUrange = () => peek(1) === "+" && (isHex(peek(2)) || peek(2) === "?");
  /** A unicode-range token (u+0-7f, u+4??), the u at `i`. */
  const urange = () => {
    i += 2;
    let k = 0;
    while (k < 6 && isHex(peek())) (i++, k++);
    let q = 0;
    while (k + q < 6 && peek() === "?") (i++, q++);
    if (q) return;
    if (peek() === "-" && isHex(peek(1))) {
      i++;
      k = 0;
      while (k < 6 && isHex(peek())) (i++, k++);
    }
  };

  while (i < n) {
    const c = peek();
    if (c === "/" && peek(1) === "*") {
      let j = i + 2;
      while (j < n && !(s[j] === "*" && s[j + 1] === "/")) j++;
      i = j >= n ? n : j + 2;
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
    else if (c === "<" && peek(1) === "!" && peek(2) === "-" && peek(3) === "-") i += 4; // CDO
    else if (variant.unicodeRange && (c === "u" || c === "U") && startsUrange()) urange();
    else if (startsIdent()) identLike();
    else i++; // whitespace, punctuation, a lone backslash and other delimiters
  }
  return out;
}

/**
 * True when user CSS contains `</style`, a NUL, or an `@import`, `@layer` or `@property`
 * at-rule as any tokenizer variant reads it.
 */
export function forbiddenCss(css: string): boolean {
  if (css.includes("\0") || STYLE_CLOSE.test(css)) return true;
  // An at-keyword token starts with a literal "@": the tokenizer only produces one when it
  // meets the "@" code point itself. An escape such as "\40" never makes one (at the start of
  // a token it begins an ident, inside a name it is part of the name), and preprocessing only
  // rewrites newlines and NUL. No "@", no at-rule: skip the scan.
  if (!css.includes("@")) return false;
  return scanVariants(css).some((v) => atKeywords(css, v).some((k) => FORBIDDEN_AT_RULES.includes(k)));
}

/**
 * The tokenizer variants that can read `css` differently from each other: the unicode-range
 * variant only differs where a literal `u+`/`U+` starts a token, and the narrow-ident variant
 * only where there is a non-ASCII character. Without either, they equal the plain scan.
 */
export function scanVariants(css: string): ScanVariant[] {
  const urange = /[uU]\+/.test(css);
  // eslint-disable-next-line no-control-regex
  const narrow = /[^\x00-\x7f]/.test(css);
  return SCAN_VARIANTS.filter((v) => (urange || !v.unicodeRange) && (narrow || !v.narrow));
}
