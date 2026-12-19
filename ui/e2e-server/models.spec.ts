import { expect, type Page, test } from "@playwright/test";

import {
  createEnvironment,
  createTable,
  grantOn,
  grantTableRead,
  invitedPerson,
  recordModel,
  skipTheWelcome,
  uniqueName,
  uploadArtifact,
  violations,
} from "./helpers";

type Request = Parameters<typeof createEnvironment>[0];

/**
 * A new environment (with its namespace `gold`): the model `gold.churn` of three versions (2 the
 * champion, 3 the challenger) with the running test `retention`, the model `gold.secret` of one
 * version, and two prediction tables, `gold.scores` and `gold.hidden_scores`, each written by the
 * test's one scoring run.
 *
 * @param request - The request context.
 * @returns The environment's name.
 */
async function lake(request: Request): Promise<string> {
  const environment = uniqueName("mdl");
  await createEnvironment(request, environment);
  await createTable(request, environment, "gold", "scores", ["id", "score"]);
  await createTable(request, environment, "gold", "hidden_scores", ["id", "score"]);
  await recordModel(request, environment, "gold.churn", 3, {
    pointers: { champion: 2, challenger: 3 },
    abTest: {
      name: "retention",
      arms: { challenger: 1000 },
      sizes: [
        { table: "gold.scores", arm: "challenger", entities: 120, rows: 120 },
        { table: "gold.scores", arm: "champion", entities: 1080, rows: 1080 },
        { table: "gold.hidden_scores", arm: "challenger", entities: 7, rows: 7 },
        { table: "gold.hidden_scores", arm: "champion", entities: 63, rows: 63 },
      ],
    },
  });
  await recordModel(request, environment, "gold.secret", 1);
  return environment;
}

/**
 * A person who may read the environment and the tables named, and nothing else.
 *
 * @param browser - The browser.
 * @param request - The request context.
 * @param environment - The environment.
 * @param tables - The tables of `gold` they may read.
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
      await grantTableRead(request, person, environment, "gold", table);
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
    const churn = page.getByRole("link", { name: "gold.churn" });
    await expect(churn).toBeVisible();
    // A model one may not read is left out, as if it did not exist.
    await expect(page.getByText("1 model", { exact: true })).toBeVisible();
    await expect(page.getByText("gold.secret")).toHaveCount(0);
    expect(await violations(page), "the list").toEqual([]);

    await churn.click();
    await expect(page.getByRole("heading", { level: 1, name: "gold.churn" })).toBeVisible();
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
        await page.goto(`/models/${environment}/gold/${name}${suffix}`);
        await expect(page.getByText(refused)).toBeVisible();
        texts.push((await page.locator("main").innerText()).replaceAll(name, "…"));
      }
      expect(texts[0], `the page ${suffix || "of the model"}`).toBe(texts[1]);
    }
    expect(await violations(page), "the refusal").toEqual([]);
    await page.context().close();
  });

  test("the Catalog page of a model's artifact points to Models, and a plain artifact's does not", async ({
    browser,
    request,
  }) => {
    const environment = await lake(request);
    await uploadArtifact(request, environment, "gold.notes", { "README.md": "# Notes\n" });
    const page = await reader(browser, request, environment, ["churn", "notes"]);
    const failed: string[] = [];
    page.on("response", (response) => {
      if (response.status() >= 400) failed.push(`${String(response.status())} ${response.url()}`);
    });
    page.on("console", (message) => {
      if (message.type() === "error") failed.push(message.text());
    });

    await page.goto(`/catalog/${environment}/gold/churn`);
    await expect(page.getByRole("heading", { level: 1, name: "churn" })).toBeVisible();
    await expect(page.getByText("This artifact is a model.")).toBeVisible();
    const link = page.getByRole("link", { name: "See its versions, pointers and drift in Models" });
    await expect(link).toHaveAttribute("href", `/models/${environment}/gold/churn`);
    expect(await violations(page), "the model's artifact").toEqual([]);
    await link.click();
    await expect(page.getByRole("heading", { level: 1, name: "gold.churn" })).toBeVisible();

    await page.goto(`/catalog/${environment}/gold/notes`);
    await expect(page.getByRole("heading", { level: 1, name: "notes" })).toBeVisible();
    // The list was asked and answered; a plain artifact gets no line.
    await page.waitForLoadState("networkidle");
    await expect(page.getByText("This artifact is a model.")).toHaveCount(0);
    expect(failed, "no request failed and nothing was logged as an error").toEqual([]);
    await page.context().close();
  });

  test("a reader sees sizes only for prediction tables they may read", async ({
    browser,
    request,
  }) => {
    const environment = await lake(request);
    const page = await reader(browser, request, environment, ["churn", "scores"]);

    await page.goto(`/models/${environment}/gold/churn/ab-tests/retention`);
    await expect(page.getByRole("heading", { level: 1, name: "A/B test retention" })).toBeVisible();
    const sizes = page.getByRole("region", { name: "Group sizes" });
    // Counts are read from the table's cells: the region also links the run by its random id,
    // which may hold any digits ("Run 637a5d42").
    await expect(sizes.getByRole("row")).toHaveCount(3);
    await expect(sizes.getByRole("cell", { name: "1,080", exact: true })).toHaveCount(2);
    await expect(sizes.getByRole("cell", { name: "120", exact: true })).toHaveCount(2);
    await expect(sizes).not.toContainText("hidden_scores");
    await expect(sizes.getByRole("cell", { name: "63", exact: true })).toHaveCount(0);
    await expect(sizes.getByRole("cell", { name: "7", exact: true })).toHaveCount(0);
    await expect(sizes.getByText("1 prediction table you may not read is left out.")).toBeVisible();
    // The sizes of each run list the same tables run by run, and leave the same one out.
    const runs = page.getByRole("region", { name: "Sizes of each scoring run" });
    await expect(runs.getByRole("cell", { name: "1,080", exact: true }).first()).toBeVisible();
    await expect(runs).not.toContainText("hidden_scores");
    await expect(runs.getByRole("cell", { name: "63", exact: true })).toHaveCount(0);
    await expect(runs.getByRole("cell", { name: "7", exact: true })).toHaveCount(0);
    expect(await violations(page), "the test").toEqual([]);
    await page.context().close();
  });
});
