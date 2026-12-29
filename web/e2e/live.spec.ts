import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

// The page as served by a running Culprit, with the API replaced by fixed answers.

const recorded = JSON.parse(readFileSync(new URL("../public/recorded/1.json", import.meta.url), "utf8"));
const started = 1_767_261_600;
const row = {
  id: 7,
  title: "Checkout is slow",
  source: "alert",
  started_at: started,
  detected_at: started + 50,
  resolved_at: null as number | null,
  suspect: "ts-order-service",
  confidence: "clear",
};
const report = { ...recorded.reports["600"], started_at: 0 };

async function answer(page: Page, incidents: object[], incident: object | null, explain = true) {
  const status = { newest: incidents.length ? started + 90 : null, messages: 10, services: 12, explain };
  await page.route("**/api/status", (route) => route.fulfill({ json: status }));
  await page.route("**/api/incidents", (route) => route.fulfill({ json: incidents }));
  await page.route("**/api/incidents/7", (route) => route.fulfill({ json: incident }));
}

test("says how to begin when there is nothing yet", async ({ page }) => {
  await answer(page, [], null);
  await page.route("**/api/stream", (route) => route.fulfill({ contentType: "text/event-stream", body: ": hi\n\n" }));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "No incidents" })).toBeVisible();
  await expect(page.getByText("culprit replay train-ticket-order-delay")).toBeVisible();
});

test("a new incident appears without reloading", async ({ page }) => {
  await answer(page, [], null);
  let send = (_: string) => {};
  const change = new Promise<string>((resolve) => (send = resolve));
  await page.route("**/api/stream", async (route) =>
    route.fulfill({ contentType: "text/event-stream", body: `retry: 100\n\n${await change}` }),
  );
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "No incidents" })).toBeVisible();
  await answer(page, [row], { ...row, alerts: ["a", "b"], report, explanation: null });
  send("event: incident\ndata: 7\n\n");
  await expect(page.getByRole("heading", { level: 2 })).toContainText("ts-order-service");
  await expect(page.getByText(/noticed 50 s later, still open, 2 alerts/)).toBeVisible();
});

test("before there is enough data, it names nobody", async ({ page }) => {
  await answer(page, [{ ...row, suspect: null }], { ...row, alerts: [], report: null, explanation: null });
  await page.route("**/api/stream", (route) => route.fulfill({ contentType: "text/event-stream", body: ": hi\n\n" }));
  await page.goto("/#/incident/7");
  await expect(page.getByText("Collecting the first 30 seconds")).toBeVisible();
});

test("asks for a summary and shows what was removed", async ({ page }) => {
  await answer(page, [row], { ...row, alerts: [], report, explanation: null });
  await page.route("**/api/stream", (route) => route.fulfill({ contentType: "text/event-stream", body: ": hi\n\n" }));
  let fails = true;
  await page.route("**/api/incidents/7/explain", (route) =>
    fails
      ? route.fulfill({ status: 503, json: { detail: "Ollama could not be reached, or took too long" } })
      : route.fulfill({
          json: {
            model: "test-model",
            statements: [{ text: "The order service is slow.", evidence: ["ts-order-service/2"] }],
            dropped: [{ text: "x", reason: "cites no evidence" }],
            checks: ["Look at its network."],
          },
        }),
  );
  await page.goto("/#/incident/7");
  await page.getByRole("button", { name: "Write a summary" }).click();
  await expect(page.getByRole("alert")).toHaveText("Ollama could not be reached, or took too long");
  fails = false;
  await page.getByRole("button", { name: "Write a summary" }).click();
  await expect(page.getByText("The order service is slow.")).toBeVisible();
  await expect(page.getByText(/1 statement was removed/)).toBeVisible();
});

test("a problem with the server is shown", async ({ page }) => {
  await page.route("**/api/**", (route) => route.fulfill({ status: 500, body: "" }));
  await page.goto("/");
  await expect(page.getByRole("alert")).toHaveText("The server answered with 500");
});
