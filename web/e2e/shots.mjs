// node e2e/shots.mjs <outDir> : screenshots of the built demo in both themes and on a phone
import { chromium } from "@playwright/test";
import { spawn } from "node:child_process";
const out = process.argv[2];
const server = spawn("npx", ["vite", "preview", "--outDir", "dist-demo", "--port", "4474", "--strictPort"], { shell: true });
await new Promise((r) => server.stdout.on("data", (d) => String(d).includes("4474") && r()));
const browser = await chromium.launch();
const shots = [
  ["order", "#/incident/1", 1360, 950, "light"], ["bug", "#/incident/3", 1360, 950, "dark"], ["carts", "#/incident/4", 1360, 950, "light"],
  ["accuracy", "#/accuracy", 1360, 950, "light"], ["phone", "#/incident/1", 390, 844, "light"], ["phone-acc", "#/accuracy", 390, 844, "dark"],
];
await Promise.all(shots.map(async ([name, hash, width, height, colorScheme]) => {
  const page = await browser.newPage({ viewport: { width, height }, colorScheme });
  page.on("console", (m) => m.type() === "error" && console.log(name, m.text()));
  page.on("pageerror", (e) => console.log(name, e.message));
  await page.goto("http://localhost:4474/" + hash);
  await page.waitForSelector("h2");
  await page.waitForTimeout(400);
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (wide > 0) console.log(name, "overflows by", wide);
  await page.screenshot({ path: `${out}/${name}.png`, fullPage: true });
}));
await browser.close();
spawn("taskkill", ["/pid", String(server.pid), "/t", "/f"]);
