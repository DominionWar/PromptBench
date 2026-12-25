import { defineConfig } from "vite";

// The Python package serves these three files, so their names never change.
export default defineConfig({
  oxc: { jsx: { runtime: "automatic", importSource: "preact" } },
  base: "./",
  build: {
    outDir: "../src/promptbench/web",
    emptyOutDir: true,
    modulePreload: false,
    rollupOptions: { output: { entryFileNames: "app.js", assetFileNames: "app[extname]" } },
  },
});
