import { expect, type Page, test } from "@playwright/test";

import { AB_TEST, MODEL_PAGE, MODELS_STUBBED, stubModels, VERSION_PAGE } from "./models";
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

  test("a person goes from the model's versions to version 7 and through each of its tabs", async ({
    page,
  }) => {
    const errors = consoleErrors(page);
    const requests: string[] = [];
    page.on("request", (request) => requests.push(request.url()));

    await openPage(page, "/versions", "gold.churn_model");
    await page.getByRole("link", { name: "7", exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`${VERSION_PAGE}$`));
    await expect(page.getByRole("heading", { level: 1, name: "Version 7" })).toBeVisible();
    await expect(page.getByRole("table", { name: "Metrics" })).toContainText("auc");
    await expect(page.getByText("model.skops")).toBeVisible();

    await page.getByRole("link", { name: "Training data" }).click();
    await expect(page.getByRole("table", { name: "Inputs" })).toContainText("4589123456789012345");
    await page.getByRole("button", { name: "Show profile of tenure_months" }).click();
    await expect(page.getByRole("table", { name: "Deciles" })).toBeVisible();

    await page.getByRole("link", { name: "Lineage", exact: true }).click();
    await expect(page.getByRole("table", { name: "Trained on" })).toContainText(
      "gold.churn_labels",
    );
    await expect(page.getByRole("region", { name: "What gold.churn_model feeds" })).toBeVisible();
    await expect(page.getByRole("table", { name: "Scored by" }).getByRole("row")).toHaveCount(3);

    await page.getByRole("link", { name: "Drift", exact: true }).click();
    const results = page.getByRole("region", {
      name: "Results of the newest run",
      exact: true,
    });
    await expect(results).toContainText("PSI 0.31, most common yearly (52.0 %)");
    await results.getByRole("button", { name: "History of tenure_months" }).click();
    await expect(page.getByRole("table", { name: "History of tenure_months" })).toBeVisible();
    await page.waitForLoadState("networkidle");

    const api = requests.filter((url) => url.includes("/api/")).map((url) => new URL(url).pathname);
    expect(api.filter((path) => !MODELS_STUBBED.includes(path))).toEqual([]);
    expect(errors).toEqual([]);
  });

  test("a person picks versions 3 and 5 on the Versions tab, compares them and reads the outcomes", async ({
    page,
  }) => {
    const errors = consoleErrors(page);
    const requests: string[] = [];
    page.on("request", (request) => requests.push(request.url()));

    await openPage(page, "/versions", "gold.churn_model");
    for (const version of [3, 5]) {
      const box = page.getByRole("checkbox", {
        name: `Pick version ${String(version)} to compare`,
      });
      await box.click();
      await expect(box).toBeChecked();
    }
    await page.getByRole("link", { name: "Compare 2 versions" }).click();
    await expect(page).toHaveURL(new RegExp(`${MODEL_PAGE}/compare\\?versions=3,5$`));
    await expect(page.getByRole("heading", { level: 1, name: "Compare" })).toBeVisible();
    const metrics = page.getByRole("table", { name: "Metrics" });
    await expect(metrics.getByRole("columnheader")).toHaveText([
      "Metric",
      "Version 3Champion",
      "Version 5Challenger",
    ]);

    await page.getByRole("button", { name: "Show the rows of gold.churn_comparison" }).click();
    await expect(
      page.getByRole("table", { name: "gold.churn_comparison: metrics" }).getByRole("row"),
    ).toHaveCount(3);
    await page.getByRole("button", { name: "Show the rows of gold.churn_ab_result" }).click();
    const groups = page.getByRole("table", { name: "gold.churn_ab_result: groups" });
    await expect(groups).toContainText("Too few rows to compare");
    await expect(groups).toContainText("-0.037 to 0.001");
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
      ["/versions/7", "Version 7"],
      ["/versions/7/training", "Version 7"],
      ["/versions/7/lineage", "Version 7"],
      ["/versions/7/drift", "Version 7"],
      [`/ab-tests/${AB_TEST}`, `A/B test ${AB_TEST}`],
      ["/compare", "Compare"],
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

    test("axe finds nothing on the list, the model's tabs, the pointer history, a version, the test and Compare", async ({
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

      await openPage(page, "/versions/7", "Version 7");
      await expect(page.getByText("model.skops")).toBeVisible();
      expect(await violations(page), "a version's Overview").toEqual([]);

      await openPage(page, "/versions/7/training", "Version 7");
      await page.getByRole("button", { name: "Show profile of plan" }).click();
      await expect(page.getByRole("table", { name: "Most common values" })).toBeVisible();
      expect(await violations(page), "a version's training data").toEqual([]);

      await openPage(page, "/versions/7/lineage", "Version 7");
      await expect(page.getByRole("table", { name: "Scored by" })).toBeVisible();
      await expect(page.getByRole("region", { name: "What gold.churn_model feeds" })).toBeVisible();
      expect(await violations(page), "a version's lineage").toEqual([]);

      await openPage(page, "/versions/7/drift", "Version 7");
      await page.getByRole("button", { name: "History of plan" }).click();
      await expect(page.getByRole("table", { name: "History of plan" })).toBeVisible();
      expect(await violations(page), "a version's drift").toEqual([]);

      await openPage(page, `/ab-tests/${AB_TEST}`, `A/B test ${AB_TEST}`);
      await expect(page.getByRole("region", { name: "2 changes" })).toBeVisible();
      expect(await violations(page), "the test").toEqual([]);

      await openPage(page, "/compare", "Compare");
      await page.getByRole("button", { name: "Show the rows of gold.churn_comparison" }).click();
      await page.getByRole("button", { name: "Show the rows of gold.churn_ab_result" }).click();
      await expect(page.getByRole("table", { name: "gold.churn_ab_result: groups" })).toBeVisible();
      await expect(
        page.getByRole("table", { name: "gold.churn_comparison: metrics" }),
      ).toBeVisible();
      expect(await violations(page), "Compare").toEqual([]);
    });
  });
}
