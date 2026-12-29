import { defineConfig } from "@playwright/test";

const serve = (folder: string, port: number) => ({
  command: `npx vite preview --outDir ${folder} --port ${port} --strictPort --bypass-lock`, // two builds of one project at a time
  port,
  reuseExistingServer: false,
});

// Both builds have to exist: npm run build && npm run build:demo
export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  reporter: "line",
  webServer: [serve("dist-demo", 4474), serve("dist", 4475)],
  projects: [
    { name: "demo", testMatch: "demo.spec.ts", use: { baseURL: "http://localhost:4474" } },
    { name: "live", testMatch: "live.spec.ts", use: { baseURL: "http://localhost:4475" } },
  ],
});
