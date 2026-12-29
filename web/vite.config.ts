import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig(({ mode }) => ({
  base: "./", // the demo is served from a subfolder on GitHub Pages
  plugins: [react()],
  build: { outDir: mode === "demo" ? "dist-demo" : "dist", copyPublicDir: mode === "demo" },
  server: {
    fs: { allow: [".."] }, // the measured accuracy is imported from bench/results
    proxy: { "/api": "http://127.0.0.1:4430" },
  },
}));
