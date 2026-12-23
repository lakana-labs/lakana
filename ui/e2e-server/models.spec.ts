import { expect, type Page, test } from "@playwright/test";

import {
  createEnvironment,
  createTable,
  grantOn,
  grantTableRead,
  invitedPerson,
  recordDeployHistory,
  recordModel,
  skipTheWelcome,
  uniqueName,
  uploadArtifact,
  violations,
} from "./helpers";

type Request = Parameters<typeof createEnvironment>[0];

/**
 * A profiled number column, as the worker stores it: 1,000 rows, the values 0 to 100.
 *
 * @param name - The column.
 * @returns The column's stored profile.
 */
function numberColumn(name: string): Record<string, unknown> {
  return {
    name,
    kind: "number",
    rows: 1000,
    nulls: 10,
    counts_only: false,
    quantiles: Array.from({ length: 101 }, (_, index) => index),
    mean: 50,
    top: null,
    other: null,
    distinct: 101,
    not_finite: 0,
    values: 990,
  };
}

/** The scoring run of the version's drift results. */
const SCORING_RUN = "5c4b3a2918f74e6d9c8b7a6f5e4d3c2b";

/**
 * A new environment with the model `gold.trained` of two versions, the newest trained on the
 * spine `gold.labels` with the feature tables `gold.features` and `gold.secret_features` and
 * profiled, and scored once into `gold.scores` and once into `gold.hidden_scores`.
 *
 * @param request - The request context.
 * @returns The environment's name.
 */
async function trainedLake(request: Request): Promise<string> {
  const environment = uniqueName("mdv");
  await createEnvironment(request, environment);
  for (const table of ["labels", "features", "secret_features", "scores", "hidden_scores"]) {
    await createTable(request, environment, "gold", table, ["id", "value"]);
  }
  const result = {
    run: SCORING_RUN,
    kind: "feature",
    state: "ok",
    pointer: "champion",
    observed: {
      measure: "psi",
      psi: 0.03,
      null_rate: 0.01,
      rows: 500,
      nulls: 5,
      median: 51,
      kind: "number",
    },
    band: { threshold: 0.2, null_rate: 0.01, null_rate_shift: 0.1, median: 50, kind: "number" },
  };
  await recordModel(request, environment, "gold.trained", 2, {
    pointers: { champion: 2 },
    trained: {
      features: [
        { name: "tenure_months", type: "int" },
        { name: "secret_score", type: "double" },
      ],
      training: [
        {
          parameter: "train",
          spine: "gold.labels",
          time: "as_of",
          tables: [
            { table: "gold.features", key: ["id"], time: null, columns: ["tenure_months"] },
            { table: "gold.secret_features", key: ["id"], time: null, columns: ["secret_score"] },
          ],
        },
      ],
      inputs: {
        train: {
          name: "gold.labels",
          kind: "training_set",
          snapshots: { "gold.labels": 11, "gold.features": 12, "gold.secret_features": 987654321 },
          version: null,
        },
      },
      profile: {
        parameter: "train",
        profile: {
          format: 1,
          rows: 1000,
          sampled: null,
          columns: [numberColumn("tenure_months"), numberColumn("secret_score")],
        },
      },
    },
    drift: [
      { ...result, column: "tenure_months", table: "gold.scores" },
      { ...result, column: "secret_score", table: "gold.hidden_scores", state: "fired" },
    ],
  });
  return environment;
}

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

/** The columns `lakana.compare` writes after the columns it compares by. */
const METRICS_COLUMNS = ["prediction", "metric", "value", "rows"];

/** The columns `lakana.compare_groups` writes after the group column. */
const GROUPS_COLUMNS = [
  "rows",
  "open",
  "missing",
  "value",
  "difference",
  "lower",
  "upper",
  "relative",
  "state",
];

/**
 * {@link lake}, with a deployed project downstream of `gold.churn`: the asset `gold.predictions`
 * scores with the model, and the assets `gold.outcome` (`lakana.compare`'s columns by
 * `model_pointer`), `gold.ab_outcome` (`lakana.compare_groups`'s by `ab_group`) and
 * `gold.hidden_outcome` (`lakana.compare`'s) read the predictions.
 *
 * @param request - The request context.
 * @returns The environment's name.
 */
async function comparedLake(request: Request): Promise<string> {
  const environment = await lake(request);
  const tables: Record<string, string[]> = {
    predictions: ["customer_id", "model_pointer", "score"],
    outcome: ["model_pointer", ...METRICS_COLUMNS],
    ab_outcome: ["ab_group", ...GROUPS_COLUMNS],
    hidden_outcome: ["model_pointer", ...METRICS_COLUMNS],
  };
  for (const [table, columns] of Object.entries(tables)) {
    await createTable(request, environment, "gold", table, columns);
  }
  const compares = (table: string): object => ({
    table: `gold.${table}`,
    kind: "sql",
    path: `assets/${table}.sql`,
    references: ["gold.predictions"],
  });
  await recordDeployHistory(request, environment, uniqueName("scoring"), [
    {
      commit: "c".repeat(40),
      jobs: [],
      manifest: {
        version: 13,
        assets: [
          {
            table: "gold.predictions",
            kind: "python",
            path: "assets/score.py",
            inputs: { model: "gold.churn" },
          },
          compares("outcome"),
          compares("ab_outcome"),
          compares("hidden_outcome"),
        ],
        edges: [],
      },
    },
  ]);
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

  test("a reader without the feature table sees the version without it", async ({
    browser,
    request,
  }) => {
    const environment = await trainedLake(request);
    const page = await reader(browser, request, environment, ["trained", "labels", "features"]);
    const asked: string[] = [];
    page.on("request", (sent) => asked.push(decodeURIComponent(sent.url())));
    const version = `/models/${environment}/gold/trained/versions/2`;

    await page.goto(`${version}/training`);
    await expect(page.getByRole("heading", { level: 1, name: "Version 2" })).toBeVisible();
    const sets = page.getByRole("region", { name: "Training sets" });
    await expect(sets.getByRole("link", { name: "gold.labels" })).toBeVisible();
    await expect(sets.getByRole("link", { name: "gold.features" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Inputs" })).toContainText("12");
    await expect(page.getByRole("region", { name: "Profile" })).toContainText("1,000 rows");
    expect(await violations(page), "the training data").toEqual([]);

    await page.getByRole("link", { name: "Lineage", exact: true }).click();
    await expect(page.getByRole("table", { name: "Trained on" })).toContainText("gold.features");
    await expect(page.getByRole("table", { name: "Scored by" })).toBeVisible();
    // The table the reader may not read is named nowhere: not in the record, not by a link, not
    // in a request.
    for (const tab of ["training", "lineage"]) {
      await page.goto(`${version}/${tab}`);
      await page.waitForLoadState("networkidle");
      await expect(page.locator("main")).not.toContainText("secret_features");
      await expect(page.locator("main")).not.toContainText("987654321");
    }
    expect(asked.filter((url) => url.includes("secret_features"))).toEqual([]);
    await page.context().close();
  });

  test("a version's drift and profile show for a reader of the model", async ({
    browser,
    request,
  }) => {
    const environment = await trainedLake(request);
    const page = await reader(browser, request, environment, ["trained", "scores"]);
    const version = `/models/${environment}/gold/trained/versions/2`;

    await page.goto(`${version}/training`);
    const profile = page.getByRole("region", { name: "Profile" });
    await expect(profile).toContainText("Profiled");
    await profile.getByRole("button", { name: "Show profile of tenure_months" }).click();
    await expect(profile.getByRole("table", { name: "Deciles" })).toBeVisible();
    // A reader of the model sees the whole training profile, a feature of an unread table too.
    await expect(profile).toContainText("secret_score");

    await page.getByRole("link", { name: "Lineage", exact: true }).click();
    const scored = page.getByRole("table", { name: "Scored by" });
    await expect(scored.getByRole("link", { name: "gold.scores" })).toBeVisible();
    await expect(scored).not.toContainText("hidden_scores");

    await page.getByRole("link", { name: "Drift", exact: true }).click();
    const results = page.getByRole("region", {
      name: "Results of the newest run",
      exact: true,
    });
    await expect(results).toContainText("tenure_months");
    await expect(results).toContainText("PSI 0.03, median 51");
    await expect(results).toContainText("secret_score");
    await expect(results).not.toContainText("hidden_scores");
    expect(await violations(page), "the drift").toEqual([]);
    await page.context().close();
  });
  test("a person without the query right sees the comparison tables and why their rows are not shown", async ({
    browser,
    request,
  }) => {
    const environment = await comparedLake(request);
    const page = await reader(browser, request, environment, [
      "churn",
      "predictions",
      "outcome",
      "ab_outcome",
    ]);
    const asked: string[] = [];
    page.on("request", (sent) => asked.push(`${sent.method()} ${decodeURIComponent(sent.url())}`));

    const listed = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        new URL(response.url()).pathname.endsWith("/comparisons"),
    );
    await page.goto(`/models/${environment}/gold/churn/compare?versions=2,3`);
    // The server's answer itself leaves the hidden table out: not listed, and not counted.
    const answer = await listed;
    expect(answer.status()).toBe(200);
    const text = await answer.text();
    expect(text).not.toContain("hidden_outcome");
    const body = JSON.parse(text) as { items: { table: string }[]; truncated: boolean };
    expect(body.items.map((item) => item.table)).toEqual(["gold.ab_outcome", "gold.outcome"]);
    expect(body.truncated).toBe(false);
    await expect(page.getByRole("heading", { level: 1, name: "Compare" })).toBeVisible();
    const outcomes = page.locator("#outcomes");
    await expect(outcomes.getByRole("link", { name: "gold.ab_outcome" })).toBeVisible();
    await expect(outcomes.getByRole("link", { name: "gold.outcome" })).toBeVisible();
    await expect(outcomes.getByText("A/B groups")).toBeVisible();
    await expect(outcomes.getByText("Metrics by pointer or version")).toBeVisible();
    // The table the reader may not read is neither listed nor counted.
    await expect(outcomes).not.toContainText("hidden_outcome");
    await expect(outcomes).not.toContainText("first 50 tables");

    await outcomes.getByRole("button", { name: "Show the rows of gold.outcome" }).click();
    await expect(
      outcomes.getByText(
        `Showing the rows runs a query as you, which needs the right to run queries in ${environment}.`,
      ),
    ).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(await violations(page), "the comparison").toEqual([]);
    // No query was sent.
    expect(asked.filter((sent) => sent.startsWith("POST") && sent.includes("/preview"))).toEqual(
      [],
    );
    await page.context().close();
  });
});
