import { expect, type Page, test } from "@playwright/test";

import {
  createEnvironment,
  createNamespace,
  createTable,
  grantOn,
  grantTableRead,
  invitedPerson,
  recordModel,
  skipTheWelcome,
  uniqueName,
  violations,
} from "./helpers";

type Request = Parameters<typeof createEnvironment>[0];

/**
 * A new environment with the namespace `ml`, the model `ml.churn` of three versions (2 the
 * champion, 3 the challenger) with the running test `retention`, the model `ml.secret` of one
 * version, and two prediction tables, `ml.scores` and `ml.hidden_scores`, each written by the
 * test's one scoring run.
 *
 * @param request - The request context.
 * @returns The environment's name.
 */
async function lake(request: Request): Promise<string> {
  const environment = uniqueName("mdl");
  await createEnvironment(request, environment);
  await createNamespace(request, environment, "ml");
  await createTable(request, environment, "ml", "scores", ["id", "score"]);
  await createTable(request, environment, "ml", "hidden_scores", ["id", "score"]);
  await recordModel(request, environment, "ml.churn", 3, {
    pointers: { champion: 2, challenger: 3 },
    abTest: {
      name: "retention",
      arms: { challenger: 1000 },
      sizes: [
        { table: "ml.scores", arm: "challenger", entities: 120, rows: 120 },
        { table: "ml.scores", arm: "champion", entities: 1080, rows: 1080 },
        { table: "ml.hidden_scores", arm: "challenger", entities: 7, rows: 7 },
        { table: "ml.hidden_scores", arm: "champion", entities: 63, rows: 63 },
      ],
    },
  });
  await recordModel(request, environment, "ml.secret", 1);
  return environment;
}

/**
 * A person who may read the environment and the tables named, and nothing else.
 *
 * @param browser - The browser.
 * @param request - The request context.
 * @param environment - The environment.
 * @param tables - The tables of `ml` they may read.
 * @returns The page, past the welcome.
 */
async function reader(
  browser: Parameters<typeof invitedPerson>[0],
  request: Request,
  environment: string,
  tables: readonly string[],
): Promise<Page> {
  const { page } = await invitedPerson(browser, request, async (person) => {
    await grantOn(request, person, "READ_ENVIRONMENT", environment);
    for (const table of tables) {
      await grantTableRead(request, person, environment, "ml", table);
    }
  });
  await skipTheWelcome(page);
  return page;
}

test.describe("the Models area against the server", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "the virtual authenticator is CDP");

  test("a person sees the models they may read and opens one", async ({ browser, request }) => {
    const environment = await lake(request);
    const page = await reader(browser, request, environment, ["churn"]);

    await page.goto(`/models?env=${environment}`);
    const churn = page.getByRole("link", { name: "ml.churn" });
    await expect(churn).toBeVisible();
    // A model one may not read is left out, as if it did not exist.
    await expect(page.getByText("1 model", { exact: true })).toBeVisible();
    await expect(page.getByText("ml.secret")).toHaveCount(0);
    expect(await violations(page), "the list").toEqual([]);

    await churn.click();
    await expect(page.getByRole("heading", { level: 1, name: "ml.churn" })).toBeVisible();
    const pointers = page.getByRole("region", { name: "Pointers" });
    await expect(pointers.getByRole("link", { name: "Version 2" })).toBeVisible();
    await expect(pointers.getByRole("link", { name: "Version 3" })).toBeVisible();
    await expect(page.getByRole("region", { name: "A/B test" })).toContainText("retention");
    expect(await violations(page), "the model").toEqual([]);

    await page.getByRole("link", { name: "Versions", exact: true }).click();
    await page.getByRole("link", { name: "3", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Version 3" })).toBeVisible();
    await expect(page.getByText("sklearn.linear_model.LogisticRegression")).toBeVisible();
    await page.context().close();
  });

  test("a person without read on the model is refused alike for every page", async ({
    browser,
    request,
  }) => {
    const environment = await lake(request);
    const page = await reader(browser, request, environment, ["churn"]);
    const refused = "You may not read this model, or there is no such page.";

    // Each page of a hidden model reads as that page of a model that does not exist: nothing
    // tells the two apart.
    for (const suffix of ["", "/versions/1", "/ab-tests/retention"]) {
      const texts: string[] = [];
      for (const name of ["secret", "nothing_here"]) {
        await page.goto(`/models/${environment}/ml/${name}${suffix}`);
        await expect(page.getByText(refused)).toBeVisible();
        texts.push((await page.locator("main").innerText()).replaceAll(name, "…"));
      }
      expect(texts[0], `the page ${suffix || "of the model"}`).toBe(texts[1]);
    }
    expect(await violations(page), "the refusal").toEqual([]);
    await page.context().close();
  });

  test("a reader sees sizes only for prediction tables they may read", async ({
    browser,
    request,
  }) => {
    const environment = await lake(request);
    const page = await reader(browser, request, environment, ["churn", "scores"]);

    await page.goto(`/models/${environment}/ml/churn/ab-tests/retention`);
    await expect(page.getByRole("heading", { level: 1, name: "A/B test retention" })).toBeVisible();
    const sizes = page.getByRole("region", { name: "Group sizes" });
    await expect(sizes).toContainText("1,080");
    await expect(sizes).toContainText("120");
    await expect(sizes).not.toContainText("hidden_scores");
    await expect(sizes).not.toContainText("63");
    await expect(sizes.getByText("1 prediction table you may not read is left out.")).toBeVisible();
    expect(await violations(page), "the test").toEqual([]);
    await page.context().close();
  });
});
