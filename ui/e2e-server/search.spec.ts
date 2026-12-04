import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import {
  administrator,
  createEnvironment,
  createNamespace,
  createServiceAccount,
  createTable,
  grantTableRead,
  invitedPerson,
  recordDeployedJob,
  recordRun,
  skipTheWelcome,
  uniqueName,
  violations,
} from "./helpers";

type Request = Parameters<typeof createEnvironment>[0];

/**
 * A new environment with two tables whose names match `orders`, so that each test reads its own
 * data on the run's one shared server.
 *
 * @param request - The request context.
 * @returns The environment's name.
 */
async function lake(request: Request): Promise<string> {
  const environment = uniqueName("srch");
  await createEnvironment(request, environment);
  await createNamespace(request, environment, "gold.sales");
  await createTable(request, environment, "gold.sales", "orders_open", ["orders_ref", "amount"]);
  await createTable(request, environment, "gold.sales", "orders_secret", ["orders_ref", "salary"]);
  return environment;
}

test("a reader sees only the hits their grants allow", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const environment = await lake(request);
  // A person whose name the administrator finds, and the reader does not.
  await createServiceAccount(request, uniqueName("orders-loader"));
  // The invited reader may read one of the two tables, and nothing else in the environment.
  const { page } = await invitedPerson(browser, request, async (name) => {
    await grantTableRead(request, name, environment, "gold.sales", "orders_open");
  });
  await skipTheWelcome(page);

  await page.goto(`/search?q=orders&env=${environment}`);
  await expect(page.getByRole("region", { name: "Tables · 1" })).toBeVisible();
  const tables = page.getByRole("region", { name: "Tables · 1" });
  await expect(tables.getByRole("link", { name: "gold.sales.orders_open" })).toBeVisible();
  await expect(page.getByText("orders_secret")).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Columns · 1" })).toBeVisible();
  // A kind the reader may not search is not shown, not even as "· 0".
  await expect(page.getByRole("region", { name: /^(Runs|People|Terms)/ })).toHaveCount(0);
  await expect(page.getByText(/Runs · 0|People · 0|Terms · 0/)).toHaveCount(0);
  await expect(page.getByText(/^No matches in/)).toHaveCount(0);
  expect(await violations(page), "the search page").toEqual([]);

  // The same in Ctrl K.
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "Search" });
  await dialog.getByRole("searchbox").fill("orders");
  await expect(dialog.getByRole("group", { name: "Tables" }).getByRole("menuitem")).toHaveCount(1);
  await expect(dialog.getByRole("group", { name: "Columns" }).getByRole("menuitem")).toHaveCount(1);
  await expect(dialog.getByRole("group", { name: /^(Runs|People|Terms)$/ })).toHaveCount(0);
  await expect(dialog).not.toContainText("orders_secret");
  await expect(dialog.getByRole("menuitem", { name: /^See all 2 results/ })).toBeVisible();
  expect(await violations(page), "the palette's matches").toEqual([]);
  await page.context().close();

  // The administrator sees both tables, and the people.
  const admin = await administrator(browser, request);
  await admin.goto(`/search?q=orders&env=${environment}`);
  await expect(admin.getByRole("region", { name: "Tables · 2" })).toBeVisible();
  await expect(admin.getByRole("region", { name: "Columns · 2" })).toBeVisible();
  await expect(admin.getByRole("region", { name: /^People · \d+/ })).toBeVisible();
  await expect(admin.getByRole("link", { name: "gold.sales.orders_secret" })).toBeVisible();
  expect(await violations(admin), "the search page as an administrator").toEqual([]);
  await admin.context().close();
});

test("a run hit opens its run page", async ({ browser, request }) => {
  const environment = uniqueName("srch");
  const repository = uniqueName("analytics");
  await createEnvironment(request, environment);
  await recordDeployedJob(request, environment, repository, {
    name: "daily_sales",
    table: "gold.daily_sales",
    cron: "0 2 * * *",
    secret: "alerts-webhook",
  });
  const id = `c0de${randomUUID().replaceAll("-", "").slice(4)}`;
  recordRun(environment, repository, { id, job: "daily_sales", startedMinutesAgo: 125 });
  const page = await administrator(browser, request);

  await page.goto(`/search?q=${id.slice(0, 4)}&env=${environment}`);
  const runs = page.getByRole("region", { name: "Runs · 1" });
  await expect(runs).toBeVisible();
  await expect(runs).toContainText("daily_sales");
  await expect(runs).toContainText("Succeeded");
  await expect(runs).toContainText("2 hours ago");
  await runs.getByRole("link", { name: "daily_sales" }).click();

  await expect(page).toHaveURL(new RegExp(`/jobs/${environment}/runs/`));
  await expect(page.getByRole("heading", { level: 1, name: /^Run of / })).toBeVisible();
  await page.context().close();
});
