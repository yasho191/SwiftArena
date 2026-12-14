// Material's own Mermaid integration overrides every classDef text color, which makes
// light-filled nodes unreadable in dark mode, so the site renders diagrams itself.
import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";

mermaid.initialize({
  startOnLoad: false,
  theme: "default",
  securityLevel: "strict",
  fontFamily: "Roboto, sans-serif",
  flowchart: { curve: "basis" },
});
await document.fonts.ready;
await mermaid.run({ querySelector: ".diagram" });
