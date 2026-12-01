// highlight.js (through lowlight's common languages), loaded on demand by ../richText.ts the first
// time a message has a fenced code block with a language. `math` is left alone: until KaTeX has
// loaded, math is a `language-math` code element, and it is never code to highlight.
import rehypeHighlight from "rehype-highlight";

export const transform = rehypeHighlight({ plainText: ["math"] });
