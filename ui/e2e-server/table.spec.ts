import { expect, type Page, test } from "@playwright/test";

import {
  administrator,
  createEnvironment,
  createNamespace,
  createRowFilter,
  createTable,
  freshPage,
  grantTableRead,
  invitedPerson,
  queryStatus,
  recordCheckResults,
  recordReference,
  signInLocally,
  skipTheTour,
  skipTheWelcome,
  uniqueName,
  violations,
} from "./helpers";

type Request = Parameters<typeof createEnvironment>[0];

/**
 * A new environment with `gold.sales.fact_sales`, so that each test reads its own data on the
 * run's one shared server.
 *
 * @param request - The request context.
 * @returns The environment's name and the table page's address.
 */
async function lake(request: Request): Promise<{ environment: string; address: string }> {
  const environment = uniqueName("tbl");
  await createEnvironment(request, environment);
  await createNamespace(request, environment, "gold.sales");
  await createTable(request, environment, "gold.sales", "fact_sales", ["id", "store_id", "amount"]);
  return { environment, address: `/catalog/${environment}/gold.sales/fact_sales` };
}

/**
 * The tab links under the heading.
 *
 * @param page - The page.
 * @returns The navigation.
 */
function tabsOf(page: Page): ReturnType<Page["getByRole"]> {
  return page.getByRole("navigation", { name: "Sections of the table" });
}

/**
 * The page's overflow to the side.
 *
 * @param page - The page.
 * @returns Pixels; zero or less when nothing scrolls sideways.
 */
function sidewaysOverflow(page: Page): Promise<number> {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

test("an administrator opens a table from the list and sees its seven tabs", async ({
  browser,
  request,
}) => {
  const { environment, address } = await lake(request);
  const page = await administrator(browser, request);

  await page.goto(`/catalog?env=${environment}&ns=gold.sales`);
  await page.locator(`a[href="${address}"]`).click();
  await expect(page).toHaveURL(new RegExp(`${address}$`));
  await expect(page.getByRole("heading", { level: 1, name: "fact_sales" })).toBeFocused();
  await expect(tabsOf(page).getByRole("link")).toHaveText([
    "Overview",
    "Columns",
    "Preview",
    "Lineage",
    "References",
    "Health",
    "Access",
  ]);
  await expect(page.getByRole("heading", { level: 2, name: "Facts" })).toBeVisible();
  await expect(page.getByText("No description yet.")).toBeVisible();
  // A table the API created is defined by no project in Git, so there is no file to show.
  await expect(page.getByText("Defined in")).toHaveCount(0);

  await tabsOf(page).getByRole("link", { name: "Columns" }).click();
  await expect(page).toHaveURL(new RegExp(`${address}/columns$`));
  const columns = page.getByRole("region", { name: "Table columns" });
  for (const column of ["id", "store_id", "amount"]) {
    await expect(columns.getByRole("cell", { name: column, exact: true })).toBeVisible();
  }

  // No worker runs here, so the preview stays queued.
  await tabsOf(page).getByRole("link", { name: "Preview" }).click();
  await expect(page).toHaveURL(new RegExp(`${address}/preview$`));
  await expect(page.getByRole("status")).toContainText("Queued");
  await page.context().close();
});

test("an administrator edits the description, sees Edited here, and goes back to the text from Git", async ({
  browser,
  request,
}) => {
  const { address } = await lake(request);
  const page = await administrator(browser, request);

  await page.goto(address);
  await expect(page.getByText("No description yet.")).toBeVisible();
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  await page.getByRole("textbox", { name: "Description" }).fill("One row per sale.");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("One row per sale.")).toBeVisible();
  await expect(page.getByText("Edited here", { exact: true })).toBeVisible();

  await page.reload();
  await expect(page.getByText("One row per sale.")).toBeVisible();
  await expect(page.getByText("Edited here", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Back to the text from Git" }).click();
  await expect(page.getByText("Edited here", { exact: true })).toHaveCount(0);
  await expect(page.getByText("One row per sale.")).toHaveCount(0);
  await expect(page.getByText("No description yet.")).toBeVisible();
  await page.context().close();
});

test("a reader sees owner and last read but no Edit", async ({ browser, browserName, request }) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const { environment, address } = await lake(request);
  const { page } = await invitedPerson(browser, request, (name) =>
    grantTableRead(request, name, environment, "gold.sales", "fact_sales"),
  );
  await skipTheWelcome(page);

  await page.goto(address);
  await expect(page.getByRole("heading", { level: 1, name: "fact_sales" })).toBeVisible();
  const facts = page.locator(".facts");
  await expect(facts.locator(".fact").filter({ hasText: "Owner" })).toContainText("admin");
  await expect(facts.locator(".fact").filter({ hasText: "Last read" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Edit", exact: true })).toHaveCount(0);
  await tabsOf(page).getByRole("link", { name: "Columns" }).click();
  await expect(page.getByRole("region", { name: "Table columns" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Edit / })).toHaveCount(0);
  await page.context().close();
});

test("a reader without the right to run queries sees the Preview line and no preview is sent", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const { environment, address } = await lake(request);
  const { page } = await invitedPerson(browser, request, (name) =>
    grantTableRead(request, name, environment, "gold.sales", "fact_sales"),
  );
  await skipTheWelcome(page);
  const sent: string[] = [];
  page.on("request", (sentRequest) => {
    if (sentRequest.method() === "POST" && sentRequest.url().includes("/preview")) {
      sent.push(sentRequest.url());
    }
  });

  await page.goto(`${address}/preview`);
  await expect(
    page.getByText(
      `Preview runs a query as you, which needs the right to run queries in ${environment}.`,
      { exact: false },
    ),
  ).toBeVisible();
  await expect(page.getByRole("grid")).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  expect(sent).toEqual([]);
  await page.context().close();
});

test("leaving the Preview tab cancels the queued preview", async ({ browser, request }) => {
  const { environment, address } = await lake(request);
  const page = await administrator(browser, request);
  const queued = page.waitForResponse(
    (response) => response.request().method() === "POST" && response.url().endsWith("/preview"),
  );

  await page.goto(`${address}/preview`);
  await expect(page.getByRole("status")).toContainText("Queued");
  const { query_id: queryId } = (await (await queued).json()) as { query_id: string };
  expect(await queryStatus(request, environment, queryId)).toBe("QUEUED");

  await tabsOf(page).getByRole("link", { name: "Overview" }).click();
  await expect(page.getByRole("heading", { level: 2, name: "Facts" })).toBeVisible();
  await expect.poll(() => queryStatus(request, environment, queryId)).toBe("CANCELLED");
  await page.context().close();
});

for (const scheme of ["light", "dark"] as const) {
  for (const width of [1280, 320]) {
    test(`axe finds nothing on every tab (${scheme}, ${String(width)} px)`, async ({
      browser,
      browserName,
      request,
    }) => {
      test.skip(browserName !== "chromium", "axe runs in Chromium only");
      const { address } = await lake(request);
      await skipTheTour(request);
      const page = await freshPage(browser);
      await page.setViewportSize({ width, height: width === 320 ? 640 : 800 });
      await page.emulateMedia({ colorScheme: scheme });
      await signInLocally(page, request);

      await page.goto(address);
      await expect(page.getByRole("heading", { level: 2, name: "Facts" })).toBeVisible();
      expect(await violations(page), "Overview").toEqual([]);
      expect(await sidewaysOverflow(page), "Overview, sideways").toBeLessThanOrEqual(0);
      await page.goto(`${address}/columns`);
      await expect(page.getByRole("region", { name: "Table columns" })).toBeVisible();
      expect(await violations(page), "Columns").toEqual([]);
      expect(await sidewaysOverflow(page), "Columns, sideways").toBeLessThanOrEqual(0);
      for (const [tab, heading] of [
        ["/lineage", "Nothing upstream or downstream."],
        ["/references", "The table's header declares no references and none point here."],
        ["/health", "Checks"],
        ["/access", "Column masks"],
      ] as const) {
        await page.goto(`${address}${tab}`);
        await expect(
          tab === "/lineage" || tab === "/references"
            ? page.getByText(heading)
            : page.getByRole("heading", { level: 2, name: heading }),
        ).toBeVisible();
        if (tab === "/access") {
          // Every level has answered, so axe sees the finished tab.
          await expect(page.getByText("No column masks on this table.")).toBeVisible();
          await expect(page.getByText("Reading the grants…")).toHaveCount(0);
        }
        expect(await violations(page), tab).toEqual([]);
        expect(await sidewaysOverflow(page), `${tab}, sideways`).toBeLessThanOrEqual(0);
      }
      await page.context().close();
    });
  }
}

test("an administrator sees who has access, by name", async ({ browser, browserName, request }) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const { environment, address } = await lake(request);
  const { page: reader, name } = await invitedPerson(browser, request, (person) =>
    grantTableRead(request, person, environment, "gold.sales", "fact_sales"),
  );
  const page = await administrator(browser, request);

  await page.goto(`${address}/access`);
  const who = page
    .locator("section.access-section")
    .filter({ has: page.getByRole("heading", { level: 2, name: "Who has access" }) })
    .first();
  await expect(who.getByRole("heading", { level: 3, name: "On this table" })).toBeVisible();
  const row = who.getByRole("row").filter({ has: page.getByRole("link", { name, exact: true }) });
  await expect(row).toHaveCount(1);
  await expect(row).toContainText("READ_TABLE");
  await expect(row.getByRole("link", { name, exact: true })).toHaveAttribute(
    "href",
    new RegExp(`${encodeURIComponent(name)}$`),
  );
  // The grants on the whole instance have a level of their own, with the administrator's role.
  const instance = who
    .locator("section.access-section")
    .filter({ has: page.getByRole("heading", { level: 3, name: "On the whole instance" }) });
  await expect(instance.getByRole("row").filter({ hasText: "Admin role" }).first()).toBeVisible();
  await page.context().close();
  await reader.context().close();
});

test("a reader's Access tab says read yes, write and drop no, with the next step", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const { environment, address } = await lake(request);
  const { page } = await invitedPerson(browser, request, (name) =>
    grantTableRead(request, name, environment, "gold.sales", "fact_sales"),
  );
  await skipTheWelcome(page);
  const asked: string[] = [];
  page.on("request", (sent) => {
    if (/\/(grants|row-filters|column-masks)\b/.test(new URL(sent.url()).pathname)) {
      asked.push(sent.url());
    }
  });

  await page.goto(`${address}/access`);
  const mine = page.getByRole("table").first();
  const answer = (action: string): ReturnType<Page["getByRole"]> =>
    mine.getByRole("row").filter({ has: page.getByRole("cell", { name: action, exact: true }) });
  await expect(answer("Read")).toContainText("Allowed");
  await expect(answer("Write")).toContainText("Not allowed");
  await expect(answer("Drop")).toContainText("Not allowed");
  await expect(answer("Edit texts")).toContainText("Not allowed");
  // The next step is a sentence, never an empty cell.
  await expect(answer("Write").getByRole("cell").last()).toHaveText(/\S{3,}/);
  await expect(answer("Edit texts").getByRole("cell").last()).toContainText("Ask the owner");
  // Only an administrator sees, and asks for, who has access.
  await expect(page.getByRole("heading", { level: 2, name: "Who has access" })).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  expect(asked).toEqual([]);
  await page.context().close();
});

test("a reader's Health tab asks without readers", async ({ browser, browserName, request }) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const { environment, address } = await lake(request);
  const { page, name } = await invitedPerson(browser, request, (person) =>
    grantTableRead(request, person, environment, "gold.sales", "fact_sales"),
  );
  await skipTheWelcome(page);
  const asked: string[] = [];
  page.on("request", (sent) => {
    if (new URL(sent.url()).pathname.endsWith("/tables/fact_sales/health")) {
      asked.push(sent.url());
    }
  });

  await page.goto(`${address}/health`);
  await expect(page.getByRole("heading", { level: 2, name: "Checks" })).toBeVisible();
  // Everyone may see how many people read the table; only an administrator sees who.
  await expect(page.getByText("0 people read it in the last 7 days.")).toBeVisible();
  await expect(page.getByRole("link", { name, exact: true })).toHaveCount(0);
  expect(asked.length).toBeGreaterThan(0);
  for (const url of asked) {
    expect(new URL(url).searchParams.get("readers"), url).toBe("false");
  }
  await page.context().close();
});

// The ACTIVITY_VIEWED entry of an administrator's read of the readers is covered by the server's
// own tests: `test_view_audit.py` in lakana-server (`test_the_readers_of_a_table_are_recorded_once`,
// `test_health_without_readers_writes_no_audit_and_needs_none`) and in lakana-core
// (`test_readers_of_a_table_are_recorded_once_per_window`). The e2e server runs no worker, so no
// one else has read a table, and the suite stays on the REST API.
test("an administrator's Health tab asks with readers, and names show only for them", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const { environment, address } = await lake(request);
  const { page: reader } = await invitedPerson(browser, request, (person) =>
    grantTableRead(request, person, environment, "gold.sales", "fact_sales"),
  );
  const page = await administrator(browser, request);
  const asked: string[] = [];
  page.on("request", (sent) => {
    if (new URL(sent.url()).pathname.endsWith("/tables/fact_sales/health")) {
      asked.push(sent.url());
    }
  });

  await page.goto(`${address}/health#readers`);
  const readers = page.getByRole("heading", { level: 2, name: "Readers" });
  await expect(readers).toBeFocused();
  // Nobody has read the table (no worker runs): the administrator gets the names section, not
  // the count line a reader gets.
  await expect(page.getByText("Nobody read the table in the last 7 days.")).toBeVisible();
  await expect(page.getByText(/people? read it in the last 7 days/)).toHaveCount(0);
  expect(asked.length).toBeGreaterThan(0);
  for (const url of asked) {
    // The server's default is to name the readers; only `readers=false` leaves them out.
    expect(new URL(url).searchParams.get("readers"), url).not.toBe("false");
  }
  await page.context().close();
  await reader.context().close();
});

test("lineage of a table no project defines says nothing is there", async ({
  browser,
  request,
}) => {
  const { address } = await lake(request);
  const page = await administrator(browser, request);

  await page.goto(`${address}/lineage`);
  await expect(page.getByText("Nothing upstream or downstream.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Full screen" })).toHaveCount(0);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await page.context().close();
});

/**
 * {@link lake} with what the table page's views of #832 show: `gold.dim_store`, which the fact
 * table references on `store_id`, and a row filter on the fact table.
 *
 * @param request - The request context.
 * @returns The environment's name and the table page's address.
 */
async function lakeWithDependants(
  request: Request,
): Promise<{ environment: string; address: string }> {
  const lakeAnswer = await lake(request);
  const { environment } = lakeAnswer;
  // A new environment has the namespace `gold` already.
  await createTable(request, environment, "gold", "dim_store", ["store_id", "city"]);
  recordReference(environment, "gold.sales.fact_sales", "store_id", "gold.dim_store", "store_id");
  await createRowFilter(request, {
    principal: "admin",
    group: null,
    environment,
    namespace: "gold.sales",
    table: "fact_sales",
    expression: "store_id = '1'",
  });
  return lakeAnswer;
}

test("the Lineage tab lists what depends on the table, and a row opens its place", async ({
  browser,
  request,
}) => {
  const { address } = await lakeWithDependants(request);
  const page = await administrator(browser, request);

  await page.goto(`${address}/lineage`);
  const panel = page.getByRole("region", { name: /^If this table changes/ });
  await expect(panel.getByRole("heading", { level: 2 })).toHaveText(
    "If this table changes: 2 things depend on it",
  );
  // The row filter and the reference, each with its row under the heading row.
  await expect(
    panel.getByRole("row", { name: /^Row filter on gold\.sales\.fact_sales/ }),
  ).toBeVisible();
  await expect(
    panel.getByRole("row", { name: /→ gold\.dim_store\.store_id Reference/ }),
  ).toBeVisible();
  const link = panel.getByRole("link").first();
  const to = await link.getAttribute("href");
  expect(to).toMatch(new RegExp(`^${address}/(access|references)$`));
  await link.click();
  await expect(page).toHaveURL(new RegExp(`${to ?? ""}$`));
  await expect(page.getByRole("alert")).toHaveCount(0);
  await page.context().close();
});

test("the References tab shows how the table joins to the table it references", async ({
  browser,
  request,
}) => {
  const { environment, address } = await lakeWithDependants(request);
  const page = await administrator(browser, request);

  await page.goto(`${address}/references`);
  await page.getByRole("button", { name: "How does this join to…" }).click();
  const dialog = page.getByRole("dialog", { name: "How fact_sales joins to another table" });
  await dialog.getByRole("combobox", { name: "Table" }).fill("gold.dim_store");
  await expect(page.getByRole("option").first()).toBeAttached();
  await page.keyboard.press("Escape");
  await dialog.getByRole("button", { name: "Show the path" }).click();
  await expect(dialog.getByText("The shortest path: 1 step")).toBeVisible();
  const path = dialog.getByRole("list", { name: "Path 1" });
  await expect(path).toContainText("store_id");
  await expect(path.getByRole("link", { name: "gold.dim_store" })).toHaveAttribute(
    "href",
    `/catalog/${environment}/gold/dim_store`,
  );
  expect(await violations(page)).toEqual([]);
  await page.context().close();
});

test("a check's history opens from the Health tab and lists every result, newest first", async ({
  browser,
  request,
}) => {
  const { environment, address } = await lake(request);
  await recordCheckResults(
    request,
    environment,
    uniqueName("checks"),
    "gold.sales.fact_sales",
    "amount_positive",
    ["PASSED", "FAILED"],
  );
  const page = await administrator(browser, request);

  await page.goto(`${address}/health`);
  await page.getByRole("link", { name: /amount_positive/ }).click();
  await expect(page).toHaveURL(/\/health\?check=/);
  const dialog = page.getByRole("dialog", { name: /^History of .*amount_positive$/ });
  const rows = dialog.getByRole("row");
  // The heading row and the two results, the failure first.
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(1)).toContainText("Failed");
  await expect(rows.nth(2)).toContainText("Passed");
  expect(await violations(page)).toEqual([]);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await page.context().close();
});
