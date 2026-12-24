/** Form fields from a flat JSON Schema: the Form widget's, and an MCP server's question. */
import { useState } from "react";

type Kind = "string" | "number" | "integer" | "boolean" | "enum";
type Format = "email" | "uri" | "date" | "date-time";
type Value = string | number | boolean;
interface Option {
  /** The option's value in the page. */
  id: string;
  label: string;
  value: string;
}
export interface Field {
  /** Names the field in the page. The Form widget uses the field's name. */
  key: string;
  name: string;
  kind: Kind;
  label: string;
  required: boolean;
  options: Option[];
  /** Below: only for an MCP server's form. */
  mcp?: true;
  description?: string;
  format?: Format;
  low?: number;
  high?: number;
  initial?: string | boolean;
  /** The default behind `initial`, when the input can't show all of it. */
  exact?: string;
}

const INPUT_TYPE: Record<Format, string> = { email: "email", uri: "url", date: "date", "date-time": "datetime-local" };

/**
 * Flat JSON Schema -> fields, or null if the schema is not displayable.
 *
 * `mcp`: the schema comes from an MCP server, as Loquent rebuilt it. Its field names and choice
 * values are raw and may hold invisible characters, so they stay out of the page: only the
 * escaped `title` and `enumNames` are used, and a schema without them is not displayable.
 */
export function parseSchema(schema: unknown, mcp = false): Field[] | null {
  if (!schema || typeof schema !== "object") return null;
  const s = schema as Record<string, unknown>;
  const props = s.properties;
  if (!props || typeof props !== "object" || Array.isArray(props)) return null;
  const req = s.required ?? [];
  if (!Array.isArray(req) || !req.every((r) => typeof r === "string")) return null;
  const fields: Field[] = [];
  for (const [name, spec] of Object.entries(props)) {
    if (!spec || typeof spec !== "object") return null;
    const p = spec as Record<string, unknown>;
    const title = typeof p.title === "string" && p.title ? p.title : null;
    if (mcp && title === null) return null;
    let kind: Kind;
    let options: Option[] = [];
    if (p.enum !== undefined) {
      if (!Array.isArray(p.enum) || p.enum.length === 0 || !p.enum.every((e) => typeof e === "string")) return null;
      kind = "enum";
      const names: unknown = mcp ? p.enumNames : p.enum;
      if (!Array.isArray(names) || names.length !== p.enum.length || !names.every((n) => typeof n === "string")) return null;
      options = (p.enum as string[]).map((value, i) => ({ id: mcp ? String(i) : value, label: names[i] as string, value }));
    } else if (p.type === "string" || p.type === "number" || p.type === "integer" || p.type === "boolean") {
      kind = p.type;
    } else return null;
    const field: Field = { key: mcp ? `f${fields.length}` : name, name, kind, label: title ?? name, required: req.includes(name), options };
    fields.push(mcp ? { ...field, ...mcpDetails(p, field) } : field);
  }
  if (fields.length === 0) return null;
  // A required field the form can't show could never be answered: the server would reject it.
  if (!req.every((r) => fields.some((f) => f.name === r))) return null;
  return fields;
}

function mcpDetails(p: Record<string, unknown>, f: Field): Partial<Field> {
  const out: Partial<Field> = { mcp: true };
  if (typeof p.description === "string" && p.description) out.description = p.description;
  if (f.kind === "string" && typeof p.format === "string" && Object.hasOwn(INPUT_TYPE, p.format)) out.format = p.format as Format;
  const [low, high] = f.kind === "string" ? [p.minLength, p.maxLength] : [p.minimum, p.maximum];
  if (typeof low === "number") out.low = low;
  if (typeof high === "number") out.high = high;
  const d = p.default;
  if (f.kind === "boolean") out.initial = typeof d === "boolean" ? d : undefined;
  else if (f.kind === "enum") out.initial = f.options.find((o) => o.value === d)?.id;
  else if (out.format === "date-time") {
    out.initial = typeof d === "string" ? toLocal(d) : undefined;
    if (out.initial !== undefined) out.exact = d as string;
  }
  else if (typeof d === "string" || typeof d === "number") out.initial = String(d);
  return out;
}

// ---------- dates ----------

const pad = (n: number, w = 2) => String(n).padStart(w, "0");

/** A moment as a datetime-local value, in the user's time zone. */
function local(d: Date): string {
  const ms = d.getMilliseconds();
  return `${pad(d.getFullYear(), 4)}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}${ms ? `.${pad(ms, 3)}` : ""}`;
}

function toLocal(rfc3339: string): string | undefined {
  const d = new Date(rfc3339);
  return Number.isNaN(d.getTime()) ? undefined : local(d);
}

/**
 * A datetime-local value as RFC 3339, with seconds and the user's offset at that moment. Null
 * when it is no date, false when the clocks skip that time.
 */
function withOffset(value: string): string | null | false {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(value)) return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  if (local(d).slice(0, 16) !== value.slice(0, 16)) return false;
  const off = -d.getTimezoneOffset();
  if (!Number.isInteger(off)) return d.toISOString(); // local mean time, long ago
  const abs = Math.abs(off);
  return `${local(d)}${off < 0 ? "-" : "+"}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

// ---------- checks ----------

type Checked = { error?: string; omit?: boolean; value?: Value };

function check(f: Field, d: string | boolean | undefined): Checked {
  if (f.kind === "boolean") return f.mcp && d === undefined && !f.required ? { omit: true } : { value: d === true };
  const raw = typeof d === "string" ? d : "";
  if (raw === "" || (f.kind !== "string" && raw.trim() === "")) return f.required ? { error: "This field is required." } : { omit: true };
  if (f.kind === "enum") {
    const chosen = f.options.find((o) => o.id === raw);
    return chosen ? { value: chosen.value } : { error: "Choose one of the options." };
  }
  if (f.kind === "string") return f.mcp ? checkText(f, raw) : { value: raw };
  const n = Number(raw);
  if (!Number.isFinite(n)) return { error: "Enter a valid number." };
  if (f.kind === "integer" && !Number.isInteger(n)) return { error: "Enter a whole number." };
  if (f.mcp && Number.isInteger(n) && !Number.isSafeInteger(n)) return { error: "This number is too large to be sent exactly." };
  if (f.low !== undefined && n < f.low) return { error: `Enter a number of at least ${f.low}.` };
  if (f.high !== undefined && n > f.high) return { error: `Enter a number of at most ${f.high}.` };
  return { value: n };
}

// The server's own rules (ui.py, FORMATS), so that nothing passes here and is refused there.
const EMAIL = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$/;
const URI = /^[A-Za-z][A-Za-z0-9+.-]*:(?:[A-Za-z0-9._~:/?#[\]@!$&'()*+,;=-]|%[0-9A-Fa-f]{2})+$/;

function parses(uri: string): boolean {
  try {
    return !!new URL(uri);
  } catch {
    return false;
  }
}

function checkText(f: Field, raw: string): Checked {
  // An untouched default goes back as it came: the input shows neither its offset nor, on the
  // night the clocks go back, which of the two same times it is.
  if (f.exact !== undefined && raw === f.initial) return { value: f.exact };
  let value = raw;
  if (f.format === "email" && (raw.length > 254 || !EMAIL.test(raw))) return { error: "Enter an email address, such as name@example.com." };
  if (f.format === "uri" && !(URI.test(raw) && parses(raw))) return { error: "Enter a full address, such as https://example.com." };
  if (f.format === "date" && !/^\d{4}-\d\d-\d\d$/.test(raw)) return { error: "Enter a valid date." };
  if (f.format === "date-time") {
    const at = withOffset(raw);
    if (at === null) return { error: "Enter a valid date and time." };
    if (at === false) return { error: "This time doesn’t exist: the clocks go forward past it. Choose another." };
    value = at;
  }
  const size = [...value].length; // characters, as the server counts them
  if (f.low !== undefined && size < f.low) return { error: `Enter at least ${f.low} characters.` };
  if (f.high !== undefined && size > f.high) return { error: `Enter at most ${f.high} characters.` };
  return { value };
}

/** An answered field's value, in the words of the form. */
function show(f: Field, v: unknown): string {
  if (f.kind === "boolean") return v === true ? "Yes" : "No";
  if (f.mcp && f.kind === "enum") return f.options.find((o) => o.value === v)?.label ?? "—";
  return v === undefined || v === null || v === "" ? "—" : String(v);
}

/** The values the user sent. */
export function Values({ fields, values }: { fields: Field[]; values: unknown }) {
  const sent: Record<string, unknown> = values && typeof values === "object" ? (values as Record<string, unknown>) : {};
  return (
    <dl className="lq-widget-values">
      {fields
        .filter((f) => Object.hasOwn(sent, f.name))
        .map((f) => (
          <div key={f.key}>
            <dt>{f.label}</dt>
            <dd>{show(f, sent[f.name])}</dd>
          </div>
        ))}
    </dl>
  );
}

// ---------- state and inputs ----------

/** The draft of a form and its errors. Maps, because a server picks the names. */
export function useFields(itemId: string, fields: Field[]) {
  const [draft, setDraft] = useState<ReadonlyMap<string, string | boolean>>(() => new Map(fields.flatMap((f) => (f.initial === undefined ? [] : [[f.key, f.initial] as const]))));
  const [errors, setErrors] = useState<ReadonlyMap<string, string>>(new Map());
  const idOf = (f: Field) => `f-${itemId}-${f.key}`;

  const set = (key: string, v: string | boolean) => {
    setDraft((d) => new Map(d).set(key, v));
    setErrors((e) => (e.has(key) ? new Map([...e].filter(([k]) => k !== key)) : e));
  };

  /** The values in `form`, or null after showing what is wrong; `invalid` is the first such input. */
  const read = (form: HTMLFormElement): { values: Record<string, Value> | null; invalid?: HTMLElement | null } => {
    // Not document.getElementById: the form may be in a shadow root.
    const inputOf = (f: Field) => [...form.elements].find((el): el is HTMLInputElement => el.id === idOf(f));
    const errs = new Map<string, string>();
    const values: [string, Value][] = [];
    for (const f of fields) {
      // Half a date, say: the input's value is "" then, and must not pass for an empty field.
      const bad = inputOf(f)?.validity?.badInput === true;
      const r: Checked = bad ? { error: "This is not a complete value." } : check(f, draft.get(f.key));
      if (r.error) errs.set(f.key, r.error);
      else if (!r.omit) values.push([f.name, r.value!]);
    }
    setErrors(errs);
    const first = fields.find((f) => errs.has(f.key));
    // fromEntries, because assigning to a name like __proto__ would not add it.
    return first ? { values: null, invalid: inputOf(first) } : { values: Object.fromEntries(values) };
  };

  return { fields, draft, errors, idOf, set, read };
}

export function FieldInputs({ fields, draft, errors, idOf, set }: Omit<ReturnType<typeof useFields>, "read">) {
  return fields.map((f) => {
    const id = idOf(f);
    const err = errors.get(f.key);
    const hint = f.format === "date-time" ? `In your time zone, ${Intl.DateTimeFormat().resolvedOptions().timeZone}.` : "";
    const value = draft.get(f.key);
    const text = typeof value === "string" ? value : "";
    const common = {
      id,
      name: f.key,
      required: f.required,
      autoComplete: f.mcp ? "off" : undefined, // a server must not be handed what the browser remembers
      "aria-invalid": err ? true : undefined,
      "aria-describedby": [f.description && `${id}-about`, hint && `${id}-hint`, err && `${id}-err`].filter(Boolean).join(" ") || undefined,
    };
    const labelText = (
      <>
        {f.mcp ? <bdi>{f.label}</bdi> : f.label}
        {f.required && (
          <span className="lq-widget-req" aria-hidden="true">
            {" "}
            *
          </span>
        )}
      </>
    );
    // The server's words, set apart from Loquent's own hints and errors.
    const said = f.mcp ? "lq-mcp-said" : undefined;
    const description = f.description && (
      <p id={`${id}-about`} className="lq-widget-hint lq-mcp-said">
        <bdi>{f.description}</bdi>
      </p>
    );
    return (
      <div key={f.key} className={f.kind === "boolean" ? "lq-widget-field is-check" : "lq-widget-field"}>
        {f.kind === "boolean" ? (
          <label htmlFor={id}>
            <input {...common} type="checkbox" checked={value === true} onChange={(e) => set(f.key, e.target.checked)} />
            <span className={said}>{labelText}</span>
          </label>
        ) : (
          <>
            <label htmlFor={id} className={said}>
              {labelText}
            </label>
            {description}
            {f.kind === "enum" ? (
              <select {...common} value={text} onChange={(e) => set(f.key, e.target.value)}>
                <option value="">Select…</option>
                {f.options.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.label}
                  </option>
                ))}
              </select>
            ) : (
              <input
                {...common}
                type={f.kind !== "string" ? "number" : f.format ? INPUT_TYPE[f.format] : "text"}
                step={f.kind === "integer" ? 1 : f.kind === "number" ? "any" : undefined}
                value={text}
                onChange={(e) => set(f.key, e.target.value)}
              />
            )}
          </>
        )}
        {f.kind === "boolean" && description}
        {hint && (
          <p id={`${id}-hint`} className="lq-widget-hint">
            {hint}
          </p>
        )}
        {err && (
          <p id={`${id}-err`} className="lq-widget-error" role="alert">
            {err}
          </p>
        )}
      </div>
    );
  });
}
