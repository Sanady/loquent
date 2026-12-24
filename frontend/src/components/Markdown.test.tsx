import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Markdown, safeUrl } from "./Markdown";

describe("Markdown", () => {
  // Review Focus 5
  it("markdown renders script and onerror inert, strips javascript: links", () => {
    const md = [
      "<script>window.__pwned = 1</script>",
      "",
      '<img src="x" onerror="window.__pwned = 2">',
      "",
      '<a href="javascript:alert(1)">raw anchor</a>',
      "",
      "[click me](javascript:alert(1))",
      "",
      "[shouty](JaVaScRiPt:alert(1))",
      "",
      "[tabbed](java&#x09;script:alert(1))",
      "",
      "[data](data:text/html;base64,PHNjcmlwdD4=)",
      "",
      "![img](javascript:alert(1))",
      "",
      "[ok](https://example.com/a) [mail](mailto:a@b.c) [rel](./docs/page)",
    ].join("\n");
    const { container } = render(<Markdown text={md} />);

    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
    for (const el of Array.from(container.querySelectorAll("*"))) {
      for (const attr of Array.from(el.attributes)) {
        expect(attr.name.startsWith("on")).toBe(false);
      }
    }
    const hrefs = Array.from(container.querySelectorAll("a")).map((a) => a.getAttribute("href") ?? "");
    const srcs = Array.from(container.querySelectorAll("img")).map((i) => i.getAttribute("src") ?? "");
    for (const u of [...hrefs, ...srcs]) {
      expect(u.replace(/[\s\u0000-\u001f]/g, "").toLowerCase()).not.toMatch(/^(javascript|data|vbscript):/);
    }
    // The javascript: link still renders as an (inert) anchor.
    const clickMe = Array.from(container.querySelectorAll("a")).find((a) => a.textContent === "click me");
    expect(clickMe).toBeDefined();
    expect(clickMe!.getAttribute("href") ?? "").toBe("");
    expect(hrefs).toContain("https://example.com/a");
    expect(hrefs).toContain("mailto:a@b.c");
    expect(hrefs).toContain("./docs/page");
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
    // Raw HTML tags are dropped (their inner text survives only as plain text, never as markup).
    expect(Array.from(container.querySelectorAll("a")).some((a) => a.textContent === "raw anchor")).toBe(false);
    expect(container.querySelector("img[src='x']")).toBeNull();
  });

  it("safeUrl allows only http, https, mailto and relative URLs", () => {
    expect(safeUrl("https://x.y/z")).toBe("https://x.y/z");
    expect(safeUrl("HTTP://x.y")).toBe("HTTP://x.y");
    expect(safeUrl("mailto:a@b.c")).toBe("mailto:a@b.c");
    expect(safeUrl("/abs/path")).toBe("/abs/path");
    expect(safeUrl("rel/path?q=a:b#c")).toBe("rel/path?q=a:b#c");
    expect(safeUrl("#frag")).toBe("#frag");
    expect(safeUrl("javascript:alert(1)")).toBe("");
    expect(safeUrl(" javascript:alert(1)")).toBe("");
    expect(safeUrl("java\tscript:alert(1)")).toBe("");
    expect(safeUrl("vbscript:x")).toBe("");
    expect(safeUrl("data:text/html,x")).toBe("");
    expect(safeUrl("irc://x")).toBe("");
  });

  it("code blocks highlighted and math rendered (once the lazy libraries load)", async () => {
    const LOAD = { timeout: 10_000 }; // the libraries can take a while on a busy machine
    const md = "```python\ndef f(x):\n    return x\n```\n\nInline $a^2 + b^2$ and block:\n\n$$\n\\int_0^1 x\\,dx\n$$\n";
    const { container } = render(<Markdown text={md} />);
    await waitFor(() => expect(container.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(2), LOAD);
    await waitFor(() => expect(container.querySelector("pre code")?.className).toContain("hljs"), LOAD);
    const code = container.querySelector("pre code");
    expect(code!.querySelector(".hljs-keyword")?.textContent).toBe("def");
    expect(container.querySelector(".lq-math-pending")).toBeNull();
  }, 25_000);

  it("renders GFM tables and opens links in a new tab safely", () => {
    const { container } = render(<Markdown text={"| a | b |\n|---|---|\n| 1 | 2 |\n\n[x](https://e.com)"} />);
    expect(container.querySelector("table")).not.toBeNull();
    const a = container.querySelector("a")!;
    expect(a.getAttribute("target")).toBe("_blank");
    expect(a.getAttribute("rel")).toContain("noopener");
  });
  it("an image that fails to load (e.g. CSP-blocked) falls back to its alt text", () => {
    const { container } = render(<Markdown text={"![quarterly chart](https://cdn.example.com/c.png)"} />);
    const img = container.querySelector("img")!;
    expect(img.getAttribute("src")).toBe("https://cdn.example.com/c.png");
    fireEvent.error(img);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector(".lq-img-blocked")?.textContent).toBe("quarterly chart");
  });
});

describe("Markdown lazy math and code", () => {
  // A fresh module graph per test: richText.ts keeps what has loaded at module level.
  async function fresh() {
    vi.resetModules();
    const [{ Markdown }, rich] = await Promise.all([import("./Markdown"), import("./richText")]);
    return { Markdown, rich };
  }

  it("renders plain text and code first, then math and highlighting after the awaited import", async () => {
    const { Markdown, rich } = await fresh();
    const md = "```js\nconst a = 1;\n```\n\nInline $x^2$ and\n\n$$\ny = mx + b\n$$\n";
    const { container } = render(<Markdown text={md} />);
    // Before the libraries arrive: the code block with its plain source, TeX as plain text.
    const block = container.querySelector('[data-lq-part~="code-block"]');
    expect(block?.querySelector(".lq-code-lang")?.textContent).toBe("js");
    expect(block?.querySelector("pre code")?.textContent).toBe("const a = 1;\n");
    expect(container.querySelector(".katex")).toBeNull();
    expect(container.querySelector("code.math-inline")?.textContent).toBe("x^2");
    expect(container.querySelector(".lq-math-pending")?.textContent).toBe("y = mx + b");
    expect(container.querySelectorAll('[data-lq-part~="code-block"]')).toHaveLength(1); // math is not a code block

    await act(() => Promise.all([rich.loadRich("math"), rich.loadRich("code")]));
    expect(rich.richLoaded("math") && rich.richLoaded("code")).toBe(true);
    expect(container.querySelectorAll(".katex")).toHaveLength(2);
    expect(container.querySelector(".katex-display")).not.toBeNull();
    expect(container.querySelector(".lq-math-pending")).toBeNull();
    expect(container.querySelector("pre code.hljs .hljs-keyword")?.textContent).toBe("const");
  });

  it("a failed load keeps the plain text, warns, and throws nothing", async () => {
    vi.resetModules();
    vi.doMock("./richText/math", () => {
      throw new Error("offline");
    });
    vi.doMock("./richText/code", () => {
      throw new Error("offline");
    });
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      const [{ Markdown }, rich] = await Promise.all([import("./Markdown"), import("./richText")]);
      const { container } = render(<Markdown text={"Inline $x^2$\n\n```js\nconst a = 1;\n```"} />);
      await act(() => Promise.all([rich.loadRich("math"), rich.loadRich("code")]));
      await act(async () => {});
      expect(rich.richLoaded("math") || rich.richLoaded("code")).toBe(false);
      expect(container.querySelector("code.math-inline")?.textContent).toBe("x^2");
      expect(container.querySelector("pre code")?.textContent).toBe("const a = 1;\n");
      expect(container.querySelector(".katex, .hljs")).toBeNull();
      const messages = warn.mock.calls.map((c) => String(c[0]));
      expect(messages).toContain("[loquent] could not load math rendering");
      expect(messages).toContain("[loquent] could not load code highlighting");
    } finally {
      warn.mockRestore();
      vi.doUnmock("./richText/math");
      vi.doUnmock("./richText/code");
    }
  });

  it("loads neither library for a message without math or a fenced code block", async () => {
    const { Markdown, rich } = await fresh();
    render(<Markdown text={"Just **text**, `inline code`, $42 and an indented\n\n    block"} />);
    await act(async () => {});
    expect(rich.richLoaded("math")).toBe(false);
    expect(rich.richLoaded("code")).toBe(false);
  });

  it("loads only what a message needs, after it renders", async () => {
    const { Markdown, rich } = await fresh();
    const { container } = render(<Markdown text={"```python\nprint(1)\n```"} />);
    await waitFor(() => expect(container.querySelector("pre code.hljs")).not.toBeNull());
    expect(rich.richLoaded("code")).toBe(true);
    expect(rich.richLoaded("math")).toBe(false);
  });

  it("a math fence is never highlighted as code while KaTeX loads", async () => {
    const { Markdown, rich } = await fresh();
    await rich.loadRich("code");
    const { container } = render(<Markdown text={"```math\na + b\n```"} />);
    expect(container.querySelector(".lq-math-pending")?.textContent).toBe("a + b\n");
    expect(container.querySelector(".hljs")).toBeNull();
    await waitFor(() => expect(container.querySelector(".katex-display")).not.toBeNull());
  });
});
