// KaTeX, loaded on demand by ../richText.ts the first time a message has math. Its stylesheet is
// functional (math layout and fonts), so it stays as shipped and unlayered; Vite emits it as a
// same-origin CSS chunk that loads with this module (CSP style-src 'self').
import "katex/dist/katex.min.css";
import rehypeKatex from "rehype-katex";

export const transform = rehypeKatex();
