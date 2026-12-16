// Material's own Mermaid integration overrides every classDef text color, which makes
// light-filled nodes unreadable in dark mode, so the site renders diagrams itself.
import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";

mermaid.initialize({
  startOnLoad: false,
  theme: "base",
  securityLevel: "strict",
  fontFamily: "Inter, Roboto, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif",
  themeVariables: {
    fontSize: "14px",
    primaryColor: "#ffffff",
    primaryBorderColor: "#8c959f",
    primaryTextColor: "#1f2328",
    secondaryColor: "#f6f8fa",
    tertiaryColor: "#f6f8fa",
    lineColor: "#57606a",
    textColor: "#1f2328",
    clusterBkg: "#f6f8fa",
    clusterBorder: "#d0d7de",
    edgeLabelBackground: "#ffffff",
    actorBkg: "#f3e8fd",
    actorBorder: "#5b089b",
    actorTextColor: "#1f2328",
    signalColor: "#57606a",
    signalTextColor: "#1f2328",
    labelBoxBkgColor: "#f3e8fd",
    labelBoxBorderColor: "#5b089b",
    loopTextColor: "#41066e",
    noteBkgColor: "#fff8ec",
    noteBorderColor: "#f0c27a",
    activationBkgColor: "#f3e8fd",
    sequenceNumberColor: "#ffffff",
  },
  flowchart: { curve: "basis", nodeSpacing: 36, rankSpacing: 48, padding: 14 },
  sequence: { mirrorActors: false, actorMargin: 60, messageFontSize: 14 },
});
await document.fonts.ready;
await mermaid.run({ querySelector: ".diagram" });
