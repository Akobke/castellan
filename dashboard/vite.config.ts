import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The build output is committed, so servers that run Castellan do not need Node.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../castellan/web/static", emptyOutDir: true, assetsInlineLimit: 0 },
  server: { proxy: { "/api": "http://127.0.0.1:8787" } },
});
