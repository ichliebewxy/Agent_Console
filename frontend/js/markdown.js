// Only sanitized assistant Markdown can be inserted via v-html.
const markdownMethods = {
  configureMarked() {
    marked.setOptions({
      highlight(code, lang) {
        const language = hljs.getLanguage(lang) ? lang : "plaintext";
        return hljs.highlight(code, { language }).value;
      },
      langPrefix: "hljs language-",
      breaks: true,
      gfm: true,
    });
    if (window.DOMPurify) {
      DOMPurify.addHook("afterSanitizeAttributes", (node) => {
        for (const attribute of ["href", "src"]) {
          if (!node.hasAttribute(attribute)) continue;
          try {
            const url = new URL(node.getAttribute(attribute), window.location.href);
            const allowed = attribute === "href"
              ? ["http:", "https:", "mailto:"].includes(url.protocol)
              : ["http:", "https:"].includes(url.protocol);
            if (!allowed) node.removeAttribute(attribute);
          } catch (_) {
            node.removeAttribute(attribute);
          }
        }
      });
    }
  },

  parseMarkdown(text) {
    if (!window.DOMPurify) return this.escapeHtml(text);
    return DOMPurify.sanitize(marked.parse(text || ""), {
      USE_PROFILES: { html: true },
      FORBID_TAGS: ["style", "iframe", "object", "embed", "form", "input", "button", "textarea", "select", "option"],
      FORBID_ATTR: ["style", "target", "srcset"],
      ALLOW_DATA_ATTR: false,
    });
  },

  escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  },
};
Object.assign(window.NebulaNestApp.methods, markdownMethods);
