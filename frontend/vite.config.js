import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const staticSubpathPrefix = () => ({
  name: "static-subpath-prefix",
  transformIndexHtml(html) {
    return html
      .replaceAll('src="./dist/', 'src="static/dist/')
      .replaceAll('href="./dist/', 'href="static/dist/');
  },
});

export default defineConfig({
  plugins: [react(), staticSubpathPrefix()],
  // Relative base + static/ prefix so `static/dist/...` resolves cleanly at BOTH `/` (local) and `/zl/` (public subpath)!
  base: "./",
  build: {
    outDir: "../web",
    emptyOutDir: false,
    assetsDir: "dist",
    sourcemap: false,
  },
});
