import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test("names the cause and shows the evidence", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 2 })).toHaveText("ts-order-service most likely caused this");
  await expect(page.getByText("Right. The recording is of a slow network in ts-order-service.")).toBeVisible();
  await expect(page.getByText("All 6 of its connections got slower, by 274 ms on average")).toBeVisible();
});

test("going back in time changes the verdict", async ({ page }) => {
  await page.goto("/#/incident/2");
  await expect(page.getByRole("heading", { level: 2 })).toContainText("ts-auth-service");
  await page.getByText("30 s", { exact: true }).click();
  await expect(page.getByRole("heading", { level: 2 })).toContainText("ts-food-service");
  await expect(page.getByText("Wrong. The recording is of a busy CPU in ts-auth-service.")).toBeVisible();
  await expect(page.getByText(/this is based on 30 s of data/)).toBeVisible();
});

test("another suspect can be looked at", async ({ page }) => {
  await page.goto("/#/incident/1");
  await page.getByRole("button", { name: /^ts-preserve-service \d/ }).click();
  await expect(page.getByRole("heading", { name: "Evidence against ts-preserve-service" })).toBeVisible();
});

test("a citation leads to its evidence", async ({ page }) => {
  await page.goto("/#/incident/1");
  const citation = page.getByRole("button", { name: /^Show evidence/ }).last();
  const id = (await citation.getAttribute("aria-label"))!.replace("Show evidence ", "");
  await citation.click();
  await expect(page.locator(`[id="${id}"]`)).toBeInViewport();
});

test("chart values can be read with the keyboard", async ({ page }) => {
  await page.goto("/#/incident/1");
  await page.getByRole("img", { name: /Response time is 47x/ }).focus();
  await expect(page.locator(".tip")).toContainText("start");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator(".tip")).toContainText("+0:10");
});

for (const colorScheme of ["light", "dark"] as const) {
  for (const path of ["/#/incident/1", "/#/incident/3", "/#/accuracy"]) {
    test(`no accessibility problems: ${path}, ${colorScheme}`, async ({ page }) => {
      await page.emulateMedia({ colorScheme });
      await page.goto(path);
      await page.getByRole("heading", { level: 2 }).waitFor();
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" | ")}`)).toEqual([]);
    });
  }
}

test("nothing is cut off on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  for (const path of ["/#/incident/1", "/#/incident/3", "/#/incident/6", "/#/accuracy"]) {
    await page.goto(path);
    await page.getByRole("heading", { level: 2 }).waitFor();
    expect(await page.evaluate(() => document.documentElement.scrollWidth), path).toBe(360);
  }
});
