import { expect, type Page, test } from "@playwright/test";

import {
  administrator,
  auditEvents,
  cancelRuns,
  createEnvironment,
  type DeployedJob,
  freshPage,
  grantOn,
  invitedPerson,
  jobNames,
  recordDeployedJob,
  recordDeployHistory,
  recordVersionSources,
  signInLocally,
  skipTheTour,
  skipTheWelcome,
  startJobRun,
  startWorker,
  uniqueName,
  violations,
} from "./helpers";

type Request = Parameters<typeof createEnvironment>[0];

/** The job each test deploys, in an environment of its own. */
const JOB: DeployedJob = {
  name: "daily_sales",
  table: "gold.daily_sales",
  cron: "0 2 * * *",
  secret: "alerts-webhook",
};

/** The schedule of {@link JOB} once the bootstrap administrator paused it: since when, by whom. */
const PAUSED_BY_ADMIN = /^daily 02:00 Europe\/Berlin · paused since .+ by admin$/;

/**
 * A new environment with a repository deployed in it that declares {@link JOB}, so that each
 * test reads its own job and runs on the run's one shared server.
 *
 * @param request - The request context.
 * @returns The environment's name and the job page's address.
 */
async function deployed(request: Request): Promise<{ environment: string; address: string }> {
  const environment = uniqueName("job");
  const repository = uniqueName("analytics");
  await createEnvironment(request, environment);
  await recordDeployedJob(request, environment, repository, JOB);
  return { environment, address: `/jobs/${environment}/job/${repository}/${JOB.name}` };
}

/**
 * Opens the job's page and waits for its facts.
 *
 * @param page - The page.
 * @param address - The job page's address.
 */
async function openJob(page: Page, address: string): Promise<void> {
  await page.goto(address);
  await expect(page.getByRole("heading", { level: 1, name: JOB.name })).toBeVisible();
  await expect(page.getByText(/^Notifies on failure/)).toBeVisible();
}

/**
 * The run's facts on the job page.
 *
 * @param page - The page.
 * @returns The facts.
 */
function runFacts(page: Page): ReturnType<Page["locator"]> {
  return page.locator(".jobs-run .jobs-facts-list");
}

test("an administrator sees the job's facts, starts a run that stays queued with no worker, and cancels it", async ({
  browser,
  request,
}) => {
  // Its own steps, the wait of up to 60 s for the worker's work among them; `startWorker` and
  // its stop add the time they take.
  test.setTimeout(90_000);
  const { address } = await deployed(request);
  const page = await administrator(browser, request);

  await openJob(page, address);
  await expect(
    page.getByText(
      `Notifies on failure, recovery, column changes, health signals and model drift · Slack · via secret ${JOB.secret}`,
    ),
  ).toBeVisible();
  await expect(page.getByText(/^daily 02:00 Europe\/Berlin · next run /)).toBeVisible();
  await expect(page.getByText("No run of this job in this period.")).toBeVisible();

  // The server runs no worker: the run stays queued.
  const runNow = page.getByRole("button", { name: "Run now" });
  await runNow.click();
  await expect(
    page.getByRole("status").filter({ hasText: `Started a run of ${JOB.name}.` }),
  ).toBeVisible();
  await expect(page).toHaveURL(/\?run=[0-9a-f-]+$/);
  await expect(runFacts(page)).toContainText("Queued");
  await expect(runNow).toBeFocused();

  await page.getByRole("button", { name: "Cancel run" }).click();
  const ask = page.getByRole("dialog", { name: `Cancel the run of ${JOB.name}?` });
  await expect(ask).toContainText("Finished tasks stay done.");
  await ask.getByRole("button", { name: "Cancel run" }).click();
  await expect(ask).toBeHidden();
  // The server only records the cancel; the scheduler of a worker carries it out.
  await expect(page.getByRole("status").filter({ hasText: "Cancelling…" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel run" })).toHaveCount(0);
  const stopWorker = await startWorker(request);
  try {
    await expect(runFacts(page)).toContainText("Cancelled", { timeout: 60_000 });
    await expect(page.getByRole("status").filter({ hasText: "Cancelling…" })).toHaveCount(0);
  } finally {
    await stopWorker();
  }
  await page.context().close();
});

test("Pause schedule and Resume schedule change the job's facts", async ({ browser, request }) => {
  const { address } = await deployed(request);
  const page = await administrator(browser, request);

  await openJob(page, address);
  await page.getByRole("button", { name: "Pause schedule" }).click();
  const ask = page.getByRole("dialog", { name: `Pause the schedule of ${JOB.name}?` });
  await expect(ask).toContainText("A run that is running finishes.");
  await ask.getByRole("button", { name: "Pause schedule" }).click();
  await expect(page.getByText(PAUSED_BY_ADMIN)).toBeVisible();
  await expect(
    page.getByRole("status").filter({ hasText: `Paused the schedule of ${JOB.name}.` }),
  ).toBeVisible();

  // A reload reads what the server keeps.
  await openJob(page, address);
  await expect(page.getByText(PAUSED_BY_ADMIN)).toBeVisible();
  await page.getByRole("button", { name: "Resume schedule" }).click();
  await expect(page.getByText(/^daily 02:00 Europe\/Berlin · next run /)).toBeVisible();
  await expect(page.getByRole("button", { name: "Pause schedule" })).toBeFocused();
  await page.context().close();
});

test("a reader of the environment sees the job with no control and no secret's name", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "signs in with a virtual authenticator");
  const { environment, address } = await deployed(request);
  const { page } = await invitedPerson(browser, request, (name) =>
    grantOn(request, name, "READ_ENVIRONMENT", environment),
  );
  await skipTheWelcome(page);

  await openJob(page, address);
  await expect(
    page.getByText(
      "Notifies on failure, recovery, column changes, health signals and model drift · Slack",
      {
        exact: true,
      },
    ),
  ).toBeVisible();
  await expect(page.getByText(JOB.secret)).toHaveCount(0);
  await expect(page.getByText(/^daily 02:00 Europe\/Berlin · next run /)).toBeVisible();
  for (const control of ["Run now", "Pause schedule", "Resume schedule", "Cancel run"]) {
    await expect(page.getByRole("button", { name: control })).toHaveCount(0);
  }
  await page.context().close();
});

for (const scheme of ["light", "dark"] as const) {
  for (const width of [1280, 320]) {
    test(`axe finds nothing on the real job page (${scheme}, ${String(width)} px)`, async ({
      browser,
      browserName,
      request,
    }) => {
      test.skip(browserName !== "chromium", "axe runs in Chromium only");
      const { environment, address } = await deployed(request);
      await skipTheTour(request);
      const page = await freshPage(browser);
      await page.setViewportSize({ width, height: width === 320 ? 640 : 800 });
      await page.emulateMedia({ colorScheme: scheme });
      await signInLocally(page, request);

      // The run this test starts is cancelled at the end: no worker runs here, and a queued
      // run would be picked up by the worker of a later file.
      try {
        await openJob(page, address);
        expect(await violations(page), "the job page").toEqual([]);
        await page.getByRole("button", { name: "Run now" }).click();
        await expect(runFacts(page)).toContainText("Queued");
        expect(await violations(page), "the job page with its queued run").toEqual([]);
        const run = new URL(page.url()).searchParams.get("run") ?? "";
        await page.goto(`${address.split("/job/")[0] ?? ""}/runs/${run}`);
        await expect(page.getByRole("heading", { level: 1, name: /^Run of / })).toBeVisible();
        expect(await violations(page), "the run's page").toEqual([]);
        expect(
          await page.evaluate(
            () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
          ),
        ).toBeLessThanOrEqual(0);
      } finally {
        await cancelRuns(request, environment);
      }
      await page.context().close();
    });
  }
}

/**
 * Two new environments, each with a repository deployed in it that declares {@link JOB}; the two
 * repositories' names share a tag that no other test's do, so a search for it finds only them.
 *
 * @param request - The request context.
 * @returns The tag and the two environments.
 */
async function deployedTwice(
  request: Request,
): Promise<{ tag: string; first: string; second: string }> {
  const tag = uniqueName("ledger");
  const first = uniqueName("jobs");
  const second = uniqueName("jobs");
  for (const [environment, repository] of [
    [first, `${tag}-a`],
    [second, `${tag}-b`],
  ] as const) {
    await createEnvironment(request, environment);
    await recordDeployedJob(request, environment, repository, JOB);
  }
  return { tag, first, second };
}

test("an administrator lists the job in two environments, filters to one across a reload, runs it and cancels it", async ({
  browser,
  request,
}) => {
  // Its own steps, the wait of up to 60 s for the worker's work among them; `startWorker` and
  // its stop add the time they take.
  test.setTimeout(90_000);
  const { tag, first, second } = await deployedTwice(request);
  const page = await administrator(browser, request);
  const all = page.getByRole("region", { name: "Every job listed" });
  const running = page.getByRole("region", { name: "Runs running now" });
  try {
    await page.goto(`/jobs?q=${tag}`);
    await expect(page.getByRole("heading", { level: 1, name: "Jobs" })).toBeVisible();
    await expect(all.getByRole("link", { name: JOB.name })).toHaveCount(2);
    await expect(all).toContainText(first);
    await expect(all).toContainText(second);

    await page.getByRole("button", { name: "Environment: All environments" }).click();
    await page.getByRole("option", { name: first, exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`environment=${first}`));
    await expect(all.getByRole("link", { name: JOB.name })).toHaveCount(1);

    // The choice is remembered: the list opens on it without the address naming it.
    await page.goto("/jobs");
    await expect(page.getByRole("button", { name: `Environment: ${first}` })).toBeVisible();
    await expect(all.getByRole("link", { name: JOB.name })).toHaveCount(1);
    await expect(all).not.toContainText(second);

    // The server runs no worker: the run stays queued under Running now.
    await all.getByRole("button", { name: `Run ${JOB.name}` }).click();
    await expect(page.getByText(`Started a run of ${JOB.name}.`)).toBeVisible();
    await expect(running.getByText("Queued", { exact: true })).toBeVisible();
    await running.getByRole("button", { name: `Cancel the run of ${JOB.name}` }).click();
    const ask = page.getByRole("dialog", { name: `Cancel the run of ${JOB.name}?` });
    await ask.getByRole("button", { name: "Cancel run" }).click();
    await expect(ask).toBeHidden();
    await expect(running.getByText("Cancelling…")).toBeVisible();
    // A worker carries the cancel out; the next read of the list no longer holds the run.
    const stopWorker = await startWorker(request);
    try {
      await expect(page.getByText("Nothing is running.")).toBeVisible({ timeout: 60_000 });
    } finally {
      await stopWorker();
    }
  } finally {
    await cancelRuns(request, first);
    await cancelRuns(request, second);
  }
  await page.context().close();
});

test("a reader of one environment sees only its jobs on the list, with no control", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "signs in with a virtual authenticator");
  const { tag, first, second } = await deployedTwice(request);
  const { page } = await invitedPerson(browser, request, (name) =>
    grantOn(request, name, "READ_ENVIRONMENT", first),
  );
  await skipTheWelcome(page);

  await page.goto(`/jobs?q=${tag}`);
  const all = page.getByRole("region", { name: "Every job listed" });
  await expect(all.getByRole("link", { name: JOB.name })).toHaveCount(1);
  await expect(all).toContainText(first);
  await expect(all).not.toContainText(second);
  // The column headers sort the list; no row holds a control.
  await expect(all.locator("tbody").getByRole("button")).toHaveCount(0);
  await page.getByRole("button", { name: "Environment: All environments" }).click();
  await expect(page.getByRole("option")).toHaveText(["All environments", first]);
  await page.keyboard.press("Escape");
  await page.context().close();
});

for (const scheme of ["light", "dark"] as const) {
  for (const width of [1280, 320]) {
    test(`axe finds nothing on the real Jobs list (${scheme}, ${String(width)} px)`, async ({
      browser,
      browserName,
      request,
    }) => {
      test.skip(browserName !== "chromium", "axe runs in Chromium only");
      const { environment } = await deployed(request);
      await skipTheTour(request);
      const page = await freshPage(browser);
      await page.setViewportSize({ width, height: width === 320 ? 640 : 800 });
      await page.emulateMedia({ colorScheme: scheme });
      await signInLocally(page, request);

      await page.goto(`/jobs?environment=${environment}`);
      await expect(
        page
          .getByRole("region", { name: "Every job listed" })
          .getByRole("link", { name: JOB.name }),
      ).toBeVisible();
      await expect(page.getByText("Nothing is running.")).toBeVisible();
      expect(await violations(page), "the Jobs list").toEqual([]);
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        ),
      ).toBeLessThanOrEqual(0);
      await page.context().close();
    });
  }
}

/** The job only the older version declares. */
const OLDER_JOB: DeployedJob = {
  name: "weekly_report",
  table: "gold.weekly_report",
  cron: "0 6 * * 1",
  secret: "alerts-webhook",
};

/** The older version's commit, and the current one's. */
const OLDER_COMMIT = "4f9d2a7c81b3e5f60718293a4b5c6d7e8f901234";
const CURRENT_COMMIT = "9c1e5b3a2d4f6e8a0b1c2d3e4f5a6b7c8d9e0f12";

/**
 * A new environment with a repository deployed twice: an older version that declares
 * {@link JOB} and {@link OLDER_JOB}, then the current one, which declares {@link JOB} alone.
 *
 * @param request - The request context.
 * @returns The environment's and the repository's names.
 */
async function deployedTwiceOver(
  request: Request,
): Promise<{ environment: string; repository: string }> {
  const environment = uniqueName("deploys");
  const repository = uniqueName("analytics");
  await createEnvironment(request, environment);
  await recordDeployHistory(request, environment, repository, [
    { commit: OLDER_COMMIT, jobs: [JOB, OLDER_JOB] },
    { commit: CURRENT_COMMIT, jobs: [JOB] },
  ]);
  return { environment, repository };
}

/**
 * The older deploy's Roll back to this…, by its accessible name.
 *
 * @param page - The page.
 * @param repository - The repository.
 * @returns The button.
 */
function rollBackButton(page: Page, repository: string): ReturnType<Page["getByRole"]> {
  return page.getByRole("button", { name: `Roll back to this… (${repository} at 4f9d2a7)` });
}

test("a reader of the environment sees its deploys with no rollback", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "signs in with a virtual authenticator");
  const { environment, repository } = await deployedTwiceOver(request);
  const { page } = await invitedPerson(browser, request, (name) =>
    grantOn(request, name, "READ_ENVIRONMENT", environment),
  );
  await skipTheWelcome(page);

  await page.goto(`/jobs/deploys?environment=${environment}`);
  const region = page.getByRole("region", { name: `Deploys of ${environment}` });
  await expect(region.getByRole("row")).toHaveCount(3);
  await expect(region.getByRole("row").nth(1)).toContainText("9c1e5b3 › · current");
  // The column headers sort the list; no row holds a control.
  await expect(region.locator("tbody").getByRole("button")).toHaveCount(0);
  await expect(rollBackButton(page, repository)).toHaveCount(0);
  await page.context().close();
});

test("the Runs tab lists a run queued through Run now", async ({ browser, request }) => {
  const { environment, address } = await deployed(request);
  const page = await administrator(browser, request);
  try {
    await openJob(page, address);
    await page.getByRole("button", { name: "Run now" }).click();
    await expect(runFacts(page)).toContainText("Queued");

    await page.goto(`/jobs/runs?environment=${environment}`);
    const region = page.getByRole("region", { name: "Runs listed" });
    await expect(region.getByRole("row")).toHaveCount(2);
    await expect(region.getByRole("row").nth(1)).toContainText("Queued");
    await expect(region.getByRole("link", { name: JOB.name })).toBeVisible();
    await expect(region.getByRole("row").nth(1)).toContainText("On demand");
  } finally {
    await cancelRuns(request, environment);
  }
  await page.context().close();
});

for (const scheme of ["light", "dark"] as const) {
  for (const width of [1280, 320]) {
    test(`axe finds nothing on the real Runs and Deploys tabs (${scheme}, ${String(width)} px)`, async ({
      browser,
      browserName,
      request,
    }) => {
      test.skip(browserName !== "chromium", "axe runs in Chromium only");
      const { environment, repository } = await deployedTwiceOver(request);
      await skipTheTour(request);
      const page = await freshPage(browser);
      await page.setViewportSize({ width, height: width === 320 ? 640 : 800 });
      await page.emulateMedia({ colorScheme: scheme });
      await signInLocally(page, request);
      const overflow = (): Promise<number> =>
        page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );

      await page.goto(`/jobs/runs?environment=${environment}`);
      await expect(page.getByText("No runs match these filters.")).toBeVisible();
      expect(await violations(page), "the Runs tab").toEqual([]);
      expect(await overflow()).toBeLessThanOrEqual(0);

      await page.goto(`/jobs/deploys?environment=${environment}`);
      await expect(rollBackButton(page, repository)).toBeVisible();
      expect(await violations(page), "the Deploys tab").toEqual([]);
      expect(await overflow()).toBeLessThanOrEqual(0);

      await rollBackButton(page, repository).click();
      const dialog = page.getByRole("dialog", {
        name: `Roll back ${repository} in ${environment}?`,
      });
      await expect(dialog.getByRole("button", { name: "Roll back" })).toBeVisible();
      expect(await violations(page), "the rollback dialog").toEqual([]);
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();

      await page
        .getByRole("button", { name: `Undeploy… (${repository} from ${environment})` })
        .click();
      const undeploy = page.getByRole("dialog", {
        name: `Undeploy ${repository} from ${environment}?`,
      });
      await expect(undeploy.getByRole("list", { name: "What the undeploy removes" })).toBeVisible();
      expect(await violations(page), "the undeploy dialog").toEqual([]);
      expect(await overflow()).toBeLessThanOrEqual(0);
      await page.keyboard.press("Escape");
      await expect(undeploy).toBeHidden();
      await page.context().close();
    });
  }
}

test("an administrator undeploys a repository, naming its jobs; its deploys stay, none current", async ({
  browser,
  request,
}) => {
  const { environment, repository } = await deployedTwiceOver(request);
  const page = await administrator(browser, request);

  await page.goto(`/jobs/deploys?environment=${environment}`);
  const region = page.getByRole("region", { name: `Deploys of ${environment}` });
  await expect(region.getByRole("row").nth(1)).toContainText("9c1e5b3 › · current");
  const button = page.getByRole("button", {
    name: `Undeploy… (${repository} from ${environment})`,
  });
  await expect(region.getByRole("row").nth(1).getByRole("button")).toHaveText(/^Undeploy…/);

  await button.click();
  const dialog = page.getByRole("dialog", { name: `Undeploy ${repository} from ${environment}?` });
  // The current version declares one job; no run principal is bound, so none is named.
  await expect(
    dialog.getByRole("list", { name: "What the undeploy removes" }).getByRole("listitem"),
  ).toHaveText([
    `${JOB.name}: removed, with its schedule`,
    `Its glossary terms in ${environment}`,
    "The health effects of its tables: every health signal of these tables warns",
  ]);
  await dialog.getByRole("textbox", { name: `Type ${repository} to confirm` }).fill(repository);
  await dialog.getByRole("button", { name: "Undeploy" }).click();
  await expect(dialog).toBeHidden();
  await expect(
    page.getByText(`Undeployed ${repository} from ${environment}. Its tables stay, as orphans.`),
  ).toBeVisible();
  await expect(page.locator(".jobs-rollback-note")).toBeFocused();

  // Read afresh from the server: both deploys stay listed, none is current, nothing is offered.
  await page.reload();
  await expect(region.getByRole("row")).toHaveCount(3);
  await expect(region).not.toContainText("current");
  await expect(region.locator("tbody").getByRole("button")).toHaveCount(0);
  // The job went with the deployment.
  expect(await jobNames(request, environment)).toEqual([]);
  await page.context().close();
});

test("an undeploy refused while a run is queued shows the server's sentence and stays open", async ({
  browser,
  request,
}) => {
  const { environment, repository } = await deployedTwiceOver(request);
  await startJobRun(request, environment, repository, JOB.name);
  const page = await administrator(browser, request);
  try {
    await page.goto(`/jobs/deploys?environment=${environment}`);
    await page
      .getByRole("button", { name: `Undeploy… (${repository} from ${environment})` })
      .click();
    const dialog = page.getByRole("dialog", {
      name: `Undeploy ${repository} from ${environment}?`,
    });
    await dialog.getByRole("textbox").fill(repository);
    await dialog.getByRole("button", { name: "Undeploy" }).click();
    const alert = dialog.getByRole("alert");
    await expect(alert).toContainText(
      `is active in '${environment}'; cancel it or wait for it to finish before undeploying.`,
    );
    await expect(alert).toBeFocused();
    await expect(dialog).toBeVisible();
  } finally {
    await cancelRuns(request, environment);
  }
  await page.context().close();
});

test("an administrator sends a test and reads why it failed", async ({ browser, request }) => {
  // Its own steps, the wait of up to 60 s for the worker's work among them; `startWorker` and
  // its stop add the time they take.
  test.setTimeout(90_000);
  const { address } = await deployed(request);
  const page = await administrator(browser, request);
  // The job's `notify:` names a secret the environment does not have: the first attempt fails.
  const stopWorker = await startWorker(request);
  try {
    await openJob(page, address);
    const send = page.getByRole("button", { name: "Send a test" });
    await send.click();
    const outcome = page.locator(".jobs-send-test-line[role=status]");
    await expect(outcome).toContainText("Failed", { timeout: 40_000 });
    await expect(outcome).toContainText(
      `Check the secret ${JOB.secret} and the address it holds, then send a test again.`,
    );
    await expect(outcome).toContainText(
      `Last answer: secret \`${JOB.secret}\` does not exist in this environment`,
    );
    await expect(send).toBeFocused();
  } finally {
    await stopWorker();
  }
  await page.context().close();
});

test("a reader of the environment is not offered Send a test", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "signs in with a virtual authenticator");
  const { environment, address } = await deployed(request);
  const { page } = await invitedPerson(browser, request, (name) =>
    grantOn(request, name, "READ_ENVIRONMENT", environment),
  );
  await skipTheWelcome(page);

  await openJob(page, address);
  await expect(page.getByText(/^daily 02:00 Europe\/Berlin · next run /)).toBeVisible();
  await expect(page.getByRole("button", { name: "Send a test" })).toHaveCount(0);
  await page.context().close();
});

test("a task's page of a queued run says the task has not run before", async ({
  browser,
  request,
}) => {
  const { environment, address } = await deployed(request);
  const page = await administrator(browser, request);
  try {
    // The server runs no worker: the run stays queued.
    await openJob(page, address);
    await page.getByRole("button", { name: "Run now" }).click();
    await expect(runFacts(page)).toContainText("Queued");
    const run = new URL(page.url()).searchParams.get("run") ?? "";

    await page.goto(`/jobs/${environment}/runs/${run}/tasks/${JOB.table}`);
    await expect(
      page.getByRole("heading", { level: 2, name: "History of this task" }),
    ).toBeVisible();
    await expect(page.getByText("This task has not run before.")).toBeVisible();
  } finally {
    await cancelRuns(request, environment);
  }
  await page.context().close();
});

// Last in the file: the rollback it queues stays queued while no worker runs here.
test("an administrator rolls back to the older version, naming the jobs it changes", async ({
  browser,
  request,
}) => {
  const { environment, repository } = await deployedTwiceOver(request);
  const page = await administrator(browser, request);

  await page.goto(`/jobs/deploys?environment=${environment}`);
  const region = page.getByRole("region", { name: `Deploys of ${environment}` });
  await expect(region.getByRole("row")).toHaveCount(3);
  await expect(region.getByRole("row").nth(1)).toContainText("9c1e5b3 › · current");
  // Roll back to this… on the older deploy, Undeploy… on the current one.
  await expect(region.locator("tbody").getByRole("button")).toHaveCount(2);
  const button = rollBackButton(page, repository);
  await expect(region.getByRole("row").nth(2)).toContainText("4f9d2a7");
  await expect(region.getByRole("row").nth(2)).toContainText("an account since deleted");

  await button.click();
  const dialog = page.getByRole("dialog", { name: `Roll back ${repository} in ${environment}?` });
  await expect(dialog.getByRole("list", { name: "Jobs the rollback changes" })).toBeVisible();
  await expect(dialog.getByRole("listitem")).toHaveText([
    JOB.name,
    `${OLDER_JOB.name}: back with the rollback`,
  ]);
  await dialog.getByRole("button", { name: "Roll back" }).click();
  await expect(dialog).toBeHidden();
  await expect(button).toBeFocused();
  // The server runs no worker: the rollback stays queued, and the note says it is rolling back.
  await expect(
    page.getByText(`Rolling back ${repository} in ${environment} to 4f9d2a7…`),
  ).toBeVisible();
  await page.context().close();
});

test("a deploy's commit opens its version, and one source is recorded once", async ({
  browser,
  request,
}) => {
  const environment = uniqueName("version");
  const repository = uniqueName("analytics");
  await createEnvironment(request, environment);
  await recordDeployHistory(request, environment, repository, [
    { commit: CURRENT_COMMIT, jobs: [JOB, OLDER_JOB] },
  ]);
  recordVersionSources(environment, CURRENT_COMMIT, [
    {
      table: JOB.table,
      path: "assets/gold/daily_sales.sql",
      sql: "select sale_date, sum(amount) as amount\nfrom silver.sales\ngroup by sale_date",
    },
    {
      table: OLDER_JOB.table,
      path: "assets/gold/weekly_report.sql",
      sql: "select date_trunc('week', sale_date) as week\nfrom silver.sales\ngroup by 1",
    },
  ]);
  const viewed = async (): Promise<number> =>
    (await auditEvents(request, { event_type: "SOURCE_VIEWED", limit: "500" })).filter(
      (event) => event.detail["repository"] === repository,
    ).length;
  const page = await administrator(browser, request);
  const reads: string[] = [];
  page.on("request", (sent) => {
    const url = new URL(sent.url());
    if (url.pathname.includes("/project-versions/")) reads.push(url.search);
  });
  expect(await viewed()).toBe(0);

  await page.goto(`/jobs/deploys?environment=${environment}`);
  await page
    .getByRole("region", { name: `Deploys of ${environment}` })
    .getByRole("link", { name: /^9c1e5b3/ })
    .click();
  await expect(
    page.getByRole("heading", { level: 1, name: `${repository} at 9c1e5b3` }),
  ).toBeVisible();
  const assets = page.getByRole("region", { name: "Assets of this version" });
  await expect(assets.getByRole("row")).toHaveCount(3);
  // The page reads the version without any SQL: nothing is recorded.
  expect(reads).toEqual(["?sql=false"]);
  expect(await viewed()).toBe(0);
  expect(await violations(page), "a project version's page").toEqual([]);

  // Opening one source records exactly that file.
  const open = assets.getByRole("link", { name: `${JOB.table} (show its SQL)` });
  await open.click();
  const dialog = page.getByRole("dialog", { name: `SQL of ${JOB.table}` });
  await expect(dialog.getByText("group by sale_date")).toBeVisible();
  expect(await violations(page), "an asset's SQL").toEqual([]);
  await expect.poll(viewed).toBe(1);
  const [event] = (await auditEvents(request, { event_type: "SOURCE_VIEWED" })).filter(
    (one) => one.detail["repository"] === repository,
  );
  expect(event?.detail).toEqual({
    repository,
    path: "assets/gold/daily_sales.sql",
    commit: CURRENT_COMMIT,
  });
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(open).toBeFocused();

  // Reopening reads the source again; the server records a file once per reader and commit
  // within its window (LAKANA_VIEW_AUDIT__WINDOW_MINUTES), so the count stays.
  await open.click();
  await expect(dialog.getByText("group by sale_date")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  // Another source is another file: one more.
  await assets.getByRole("link", { name: `${OLDER_JOB.table} (show its SQL)` }).click();
  await expect(page.getByRole("dialog").getByText("group by 1")).toBeVisible();
  await expect.poll(viewed).toBe(2);
  expect(reads).toEqual([
    "?sql=false",
    `?asset=${JOB.table}`,
    `?asset=${JOB.table}`,
    `?asset=${OLDER_JOB.table}`,
  ]);
  await page.context().close();
});
