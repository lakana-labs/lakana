import { expect, type Page, test } from "@playwright/test";

import { AB_TEST, MODEL_PAGE, MODELS_STUBBED, stubModels } from "./models";
import { consoleErrors, violations } from "./session";

const KEY = "lakana.preferences";

/**
 * How far the page is wider than the window.
 *
 * @param page - The page.
 * @returns The overflow in pixels; zero or less when nothing scrolls sideways.
 */
function sidewaysOverflow(page: Page): Promise<number> {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

/**
 * Opens the models of `prod` and waits for the model's row.
 *
 * @param page - The page.
 */
async function openList(page: Page): Promise<void> {
  await page.goto("/models?env=prod");
  await expect(page.getByRole("heading", { level: 1, name: "Models" })).toBeVisible();
  await expect(page.getByRole("link", { name: "gold.churn_model" })).toBeVisible();
}

/**
 * Opens a page of the model and waits for its heading.
 *
 * @param page - The page.
 * @param suffix - What follows the model's address.
 * @param heading - The page's heading.
 */
async function openPage(page: Page, suffix: string, heading: string): Promise<void> {
  await page.goto(`${MODEL_PAGE}${suffix}`);
  await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
}

test.describe("the Models area", () => {
  test.beforeEach(async ({ page }) => {
    await stubModels(page);
  });

  test("a person goes from the list to the model, a version and the A/B test, asking only for stubbed routes", async ({
    page,
  }) => {
    const errors = consoleErrors(page);
    const requests: string[] = [];
    page.on("request", (request) => requests.push(request.url()));

    await openList(page);
    const row = page.getByRole("row").filter({ hasText: "gold.churn_model" });
    await expect(row).toContainText("Needs a look");
    await row.getByRole("link", { name: "gold.churn_model" }).click();
    await expect(page).toHaveURL(new RegExp(`${MODEL_PAGE}$`));
    await expect(page.getByRole("heading", { level: 1, name: "gold.churn_model" })).toBeVisible();

    const pointers = page.getByRole("region", { name: "Pointers" });
    await pointers.getByRole("link", { name: "Version 5" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Version 5" })).toBeVisible();
    await page.goBack();

    await page.getByRole("link", { name: "A/B tests" }).click();
    await page.getByRole("link", { name: AB_TEST }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: `A/B test ${AB_TEST}` }),
    ).toBeVisible();
    await expect(page.getByRole("region", { name: "Group sizes" })).toContainText("4,812");
    await page.waitForLoadState("networkidle");

    const api = requests.filter((url) => url.includes("/api/")).map((url) => new URL(url).pathname);
    expect(api.filter((path) => !MODELS_STUBBED.includes(path))).toEqual([]);
    expect(errors).toEqual([]);
  });

  test("no horizontal scroll at 320 px on any page of the area", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await openList(page);
    expect(await sidewaysOverflow(page), "the list").toBeLessThanOrEqual(0);
    for (const [suffix, heading] of [
      ["", "gold.churn_model"],
      ["/versions", "gold.churn_model"],
      ["/ab-tests", "gold.churn_model"],
      ["/versions/5", "Version 5"],
      [`/ab-tests/${AB_TEST}`, `A/B test ${AB_TEST}`],
    ] as const) {
      await openPage(page, suffix, heading);
      await page.waitForLoadState("networkidle");
      expect(await sidewaysOverflow(page), suffix || "overview").toBeLessThanOrEqual(0);
    }
  });
});

for (const theme of ["light", "dark"] as const) {
  test.describe(`the Models area, ${theme}`, () => {
    test.beforeEach(async ({ page }) => {
      await stubModels(page);
      await page.addInitScript(
        ([key, value]) => {
          if (window.localStorage.getItem(key ?? "") === null) {
            window.localStorage.setItem(key ?? "", value ?? "");
          }
        },
        [KEY, JSON.stringify({ theme, language: "en" })],
      );
    });

    test("axe finds nothing on the list, the model's tabs, the pointer history, a version and the test", async ({
      page,
    }) => {
      await openList(page);
      expect(await violations(page), "the list").toEqual([]);

      await openPage(page, "", "gold.churn_model");
      await expect(page.getByRole("region", { name: "Drift" })).toBeVisible();
      await expect(page.getByRole("region", { name: "A/B test" })).toBeVisible();
      expect(await violations(page), "the Overview").toEqual([]);

      await page.getByRole("button", { name: "History of champion" }).click();
      await expect(page.getByRole("dialog", { name: "History of champion" })).toBeVisible();
      expect(await violations(page), "the pointer's history").toEqual([]);
      await page.keyboard.press("Escape");

      await openPage(page, "/versions", "gold.churn_model");
      await expect(page.getByRole("link", { name: "7", exact: true })).toBeVisible();
      expect(await violations(page), "the Versions tab").toEqual([]);

      await openPage(page, "/ab-tests", "gold.churn_model");
      await expect(page.getByRole("link", { name: AB_TEST })).toBeVisible();
      expect(await violations(page), "the A/B tests tab").toEqual([]);

      await openPage(page, "/versions/6", "Version 6");
      expect(await violations(page), "a version").toEqual([]);

      await openPage(page, `/ab-tests/${AB_TEST}`, `A/B test ${AB_TEST}`);
      await expect(page.getByRole("region", { name: "2 changes" })).toBeVisible();
      expect(await violations(page), "the test").toEqual([]);
    });
  });
}
