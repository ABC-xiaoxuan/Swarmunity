import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const staticSubpathPrefix = () => ({
  name: "static-subpath-prefix",
  transformIndexHtml(html) {
    return html
      .replaceAll("\r\n", "\n")
      .replaceAll('src="./dist/', 'src="static/dist/')
      .replaceAll('href="./dist/', 'href="static/dist/');
  },
});

// Keep only modern .woff2 KaTeX fonts (saves ~1.1MB / 40 legacy .woff/.ttf files in dist & OTA)
const katexWoff2Only = () => ({
  name: "katex-woff2-only",
  enforce: "pre",
  transform(code, id) {
    if (id.split("?")[0].replaceAll("\\", "/").endsWith("katex/dist/katex.min.css")) {
      return {
        code: code.replace(/,url\(fonts\/[^)]+\.(?:woff|ttf)\)\s*format\("[^"]+"\)/g, ""),
        map: null,
      };
    }
    return null;
  },
});

const pagesOutDir = String(process.env.VITE_PAGES_OUT_DIR || "").trim();
const isPagesBuild = Boolean(pagesOutDir);

export default defineConfig({
  plugins: isPagesBuild ? [react(), katexWoff2Only()] : [react(), staticSubpathPrefix(), katexWoff2Only()],
  // Relative base + static/ prefix so `static/dist/...` resolves cleanly at BOTH `/` (local) and `/zl/` (public subpath)!
  base: "./",
  build: {
    outDir: isPagesBuild ? pagesOutDir : "../web",
    emptyOutDir: isPagesBuild,
    assetsDir: "dist",
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/react") || id.includes("node_modules/react-dom") || id.includes("node_modules/scheduler")) {
            return "vendor-react";
          }
          if (id.includes("node_modules/katex")) {
            return "vendor-katex";
          }
        },
      },
    },
  },
});
