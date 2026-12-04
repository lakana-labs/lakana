import { expect, test } from "@playwright/test";

import {
  createEnvironment,
  createNamespace,
  createRepository,
  createTable,
  describeTableAs,
  grantOn,
  grantTableRead,
  invitedPerson,
  recordGlossaryTerm,
  recordTableTranslation,
  skipTheWelcome,
  storedLanguageOf,
  uniqueName,
  violations,
} from "./helpers";

type Request = Parameters<typeof createEnvironment>[0];

/**
 * A new environment with `gold.sales.fact_sales` and `gold.sales.fact_secret`, so that each test
 * reads its own data on the run's one shared server.
 *
 * @param request - The request context.
 * @returns The environment's name.
 */
async function lake(request: Request): Promise<string> {
  const environment = uniqueName("gls");
  await createEnvironment(request, environment);
  await createNamespace(request, environment, "gold.sales");
  await createTable(request, environment, "gold.sales", "fact_sales", ["id", "amount"]);
  await createTable(request, environment, "gold.sales", "fact_secret", ["id", "salary"]);
  return environment;
}

test("a reader finds a term, opens it and goes to its table", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const environment = await lake(request);
  const repository = uniqueName("glossary");
  await createRepository(request, {
    name: repository,
    kind: "https",
    url: `https://github.com/acme/${repository}.git`,
  });
  // One term, linked to a table the reader may read and to one they may not.
  recordGlossaryTerm(environment, repository, {
    key: "net_revenue",
    name: "Net revenue",
    definition: "Sales after returns and discounts, before tax.",
    synonyms: ["Net sales"],
    links: [
      { table: "gold.sales.fact_sales", column: "amount" },
      { table: "gold.sales.fact_secret" },
    ],
  });
  const { page } = await invitedPerson(browser, request, async (name) => {
    await grantOn(request, name, "READ_ENVIRONMENT", environment);
    await grantTableRead(request, name, environment, "gold.sales", "fact_sales");
  });
  await skipTheWelcome(page);

  await page.goto(`/catalog?env=${environment}`);
  await page
    .getByRole("navigation", { name: "Views of the catalog" })
    .getByRole("link", { name: "Glossary" })
    .click();
  const list = page.getByRole("region", { name: "Glossary terms" });
  await expect(list.getByRole("link", { name: "Net revenue" })).toBeVisible();
  expect(await violations(page), "the Glossary").toEqual([]);

  await page.getByRole("searchbox", { name: "Search the glossary" }).fill("net sales");
  await expect(list.locator("tbody tr")).toHaveCount(1);
  await list.getByRole("link", { name: "Net revenue" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Net revenue" })).toBeVisible();
  await expect(page.getByText("Sales after returns and discounts, before tax.")).toBeVisible();

  // Only the table the reader may read is listed; the other is left out, not refused.
  const uses = page.getByRole("region", { name: "Where it is used" });
  await expect(uses.getByRole("link")).toHaveCount(1);
  await expect(uses.getByRole("link", { name: "gold.sales.fact_sales" })).toBeVisible();
  await expect(page.getByText("fact_secret")).toHaveCount(0);
  expect(await violations(page), "a term").toEqual([]);

  await uses.getByRole("link", { name: "gold.sales.fact_sales" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "fact_sales" })).toBeVisible();
  // The table's Overview names the term; its link goes back.
  await page.getByRole("link", { name: "Net revenue" }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: "Net revenue" })).toBeVisible();
  await page.context().close();
});

test("the text language chosen in the menu is the one the CLI sees", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "the virtual authenticator is CDP");
  const environment = await lake(request);
  await describeTableAs(
    request,
    environment,
    "gold.sales",
    "fact_sales",
    "Every sale, one row each.",
  );
  recordTableTranslation(
    environment,
    "gold.sales.fact_sales",
    "de",
    "description",
    "Jeder Verkauf, eine Zeile je Verkauf.",
  );
  // A person of their own, so that the stored language touches no other test.
  const { page } = await invitedPerson(browser, request, async (name) => {
    await grantOn(request, name, "READ_ENVIRONMENT", environment);
    await grantTableRead(request, name, environment, "gold.sales", "fact_sales");
  });
  await skipTheWelcome(page);
  const address = `/catalog/${environment}/gold.sales/fact_sales`;
  const choose = async (language: string): Promise<void> => {
    await page.getByRole("button", { name: /^Signed in as / }).click();
    await page.getByRole("menuitem", { name: "Language of table and column texts…" }).click();
    const dialog = page.getByRole("dialog", { name: "Language of table and column texts" });
    await dialog.locator("label", { hasText: new RegExp(`^${language}`) }).click();
    expect(await violations(page), "the dialog").toEqual([]);
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog).toBeHidden();
  };

  await page.goto(address);
  await expect(page.getByText("Every sale, one row each.")).toBeVisible();
  expect(await storedLanguageOf(page)).toBeNull();

  // The open page reads its texts again once the language is saved: no reload.
  await choose("German");
  await expect(page.getByText("Jeder Verkauf, eine Zeile je Verkauf.")).toBeVisible();
  expect(await storedLanguageOf(page)).toBe("de");
  await page.goto(address);
  await expect(page.getByText("Jeder Verkauf, eine Zeile je Verkauf.")).toBeVisible();

  await choose("Automatic");
  await expect(page.getByText("Every sale, one row each.")).toBeVisible();
  expect(await storedLanguageOf(page)).toBeNull();
  await page.context().close();
});
