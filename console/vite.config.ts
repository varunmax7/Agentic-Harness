import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "node:path";

const dirname = import.meta.dirname;

// Ops Console (§P10.2). Dev server proxies /api to `roc serve`'s FastAPI backend so the
// console can be developed with `npm run dev` against a real `uv run roc serve` process;
// the production build (`npm run build`) is served by FastAPI itself at `/` (§P10.5), where
// /api needs no proxy because both are the same origin.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(dirname, "./src"),
    },
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
    },
  },
  build: {
    outDir: "dist",
    sourcemap: true,
    chunkSizeWarningLimit: 1000,
  },
});
