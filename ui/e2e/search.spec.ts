import { expect, type Page, test } from "@playwright/test";

import { stubGlossary } from "./glossary";
import { NOTHING, SEARCH_STUBBED, stubSearch } from "./search";
import { consoleErrors, signInAsAdmin, STUBBED, SUB_PIXEL, violations } from "./session";

// Search (#832): the matches in Ctrl K and the results page, with every request stubbed.

/**
 * Records the paths of the API requests.
 *
 * @param page - The page.
 * @returns The paths, filled as requests go out.
 */
function apiPaths(page: Page): string[] {
  const paths: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path.startsWith("/api/")) {
      paths.push(path);
    }
  });
  return paths;
}

/**
 * Signs in and answers the search, the glossary's term and the table's page.
 *
 * @param page - The page.
 */
async function stubAll(page: Page): Promise<void> {
  await signInAsAdmin(page);
  await stubGlossary(page);
  await stubSearch(page);
}

test.beforeEach(async ({ page }) => {
  await stubAll(page);
});

test("Ctrl+K finds matches, Arrow Down and Enter open a column on its table's Columns tab", async ({
  page,
}) => {
  const errors = consoleErrors(page);
  const paths = apiPaths(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();

  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "Search" });
  await expect(dialog).toBeVisible();
  await page.keyboard.type("sta");

  const tables = dialog.getByRole("group", { name: "Tables" });
  await expect(tables.getByRole("menuitem")).toHaveCount(2);
  await expect(tables.getByRole("menuitem").first()).toContainText("gold.station_ranking");
  const columns = dialog.getByRole("group", { name: "Columns" });
  await expect(columns.getByRole("menuitem")).toHaveCount(3);
  await expect(columns.getByRole("menuitem").first()).toContainText("store_id");
  // The translated description that matched is the quiet second part.
  await expect(columns.getByRole("menuitem").first()).toContainText(
    "in its description: Schlüssel der Station, an der verkauft wurde (German)",
  );
  await expect(dialog.getByRole("group", { name: "Runs" }).getByRole("menuitem")).toHaveCount(2);
  await expect(dialog.getByRole("group", { name: "Runs" })).toContainText("2 hours ago");
  await expect(dialog.getByRole("group", { name: "People" }).getByRole("menuitem")).toHaveCount(2);
  await expect(dialog.getByRole("group", { name: "Terms" }).getByRole("menuitem")).toHaveCount(1);
  await expect(dialog.getByRole("menuitem", { name: /^See all 107\+ results/ })).toBeVisible();
  expect(await violations(page), "the palette with matches").toEqual([]);

  // The first match is highlighted at once: two tables, then the first column.
  await expect(dialog.getByRole("menuitem").first()).toHaveAttribute("data-focused", "true");
  for (let n = 0; n < 2; n++) {
    await page.keyboard.press("ArrowDown");
  }
  await expect(dialog.locator("[role=menuitem][data-focused]")).toContainText("store_id");
  await page.keyboard.press("Enter");

  await expect(page).toHaveURL(
    /\/catalog\/prod\/gold\.sales\/fact_sales\/columns\?column=store_id$/,
  );
  const row = page.locator("tr[aria-current='true']");
  await expect(row).toContainText("store_id");
  await expect(row.locator("td.column-name")).toBeFocused();

  expect(errors).toEqual([]);
  expect(
    paths.filter((path) => ![...STUBBED, ...SEARCH_STUBBED].includes(path)),
    "only stubbed requests",
  ).toEqual([]);
});

test("Arrow Up from the field reaches the last command, scrolled into view in the palette's list", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();
  await page.keyboard.press("Control+k");
  await page.keyboard.type("sta");
  const dialog = page.getByRole("dialog", { name: "Search" });
  await expect(dialog.getByRole("menuitem", { name: /^See all/ })).toBeVisible();
  const list = dialog.getByRole("menu");
  expect(
    await list.evaluate((node) => node.scrollHeight > node.clientHeight),
    "the matches and the commands need scrolling",
  ).toBe(true);
  await page.keyboard.press("ArrowUp");
  const last = dialog.getByRole("menuitem").last();
  await expect(last).toHaveAttribute("data-focused", "true");
  // The list scrolls to the item as it takes the highlight, so measure until it has.
  await expect
    .poll(async () => {
      const [item, box] = await Promise.all([last.boundingBox(), list.boundingBox()]);
      return (
        item !== null &&
        box !== null &&
        item.y >= box.y - 1 &&
        item.y + item.height <= box.y + box.height + 1
      );
    })
    .toBe(true);
});

test("See all opens the page; Show all, Show more and Show fewer read in place; a term opens its page", async ({
  page,
}) => {
  const errors = consoleErrors(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();
  await page.keyboard.press("Control+k");
  await page.keyboard.type("sta");
  const dialog = page.getByRole("dialog", { name: "Search" });
  await dialog.getByRole("menuitem", { name: /^See all/ }).click();

  await expect(page).toHaveURL(
    (url) => url.pathname === "/search" && url.search === "?q=sta&env=prod",
  );
  await expect(page.getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
  const columns = page.getByRole("region", { name: "Columns · 100+" });
  await expect(columns.locator("tbody tr")).toHaveCount(5);
  await expect(page.getByRole("region", { name: "Tables · 2" })).toBeVisible();
  expect(await violations(page), "the results page").toEqual([]);

  const showAll = columns.getByRole("button", { name: "Show all 100+" });
  await expect(showAll).toHaveAttribute("aria-expanded", "false");
  await showAll.click();
  await expect(columns.locator("tbody tr")).toHaveCount(25);
  await expect(columns.getByRole("button", { name: "Show fewer" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  // The focus is on the first new row.
  await expect(columns.locator("tbody tr").nth(5)).toBeFocused();

  await columns.getByRole("button", { name: "Show more" }).click();
  await expect(columns.locator("tbody tr")).toHaveCount(45);

  await columns.getByRole("button", { name: "Show fewer" }).click();
  await expect(columns.locator("tbody tr")).toHaveCount(5);
  await expect(columns.getByRole("button", { name: "Show all 100+" })).toBeVisible();

  const terms = page.getByRole("region", { name: "Terms · 1" });
  await terms.getByRole("row").filter({ hasText: "weather_station" }).click();
  await expect(page).toHaveURL(/\/catalog\/glossary\/weather_station\?env=prod$/);
  await expect(page.getByRole("heading", { level: 1, name: "Weather station" })).toBeVisible();

  expect(errors).toEqual([]);
});

test("the page's picker chooses the environment: the address holds it, and a text with nothing says so", async ({
  page,
}) => {
  const errors = consoleErrors(page);
  await page.goto("/search?q=sta&env=prod");
  await expect(page.getByRole("region", { name: "Tables · 2" })).toBeVisible();

  await page.getByRole("button", { name: /Environment/ }).click();
  await page.getByRole("option", { name: "dev" }).click();
  await expect(page).toHaveURL(/[?&]env=dev(&|$)/);
  await expect(
    page
      .locator(".search-results")
      .getByText("No table, column, run, person, or term in dev matches “sta”."),
  ).toBeVisible();

  await page.goto(`/search?q=${NOTHING}&env=prod`);
  await expect(
    page
      .locator(".search-results")
      .getByText("No table, column, run, person, or term in prod matches “qq”."),
  ).toBeVisible();

  // A text the server refuses is told in its words, with no Try again.
  await page.goto("/search?q=a%00b&env=prod");
  await expect(page.getByRole("alert")).toContainText(
    "The search text may not contain control characters.",
  );
  await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);

  expect(errors.filter((error) => !error.includes("422"))).toEqual([]);
});

test("Escape closes the palette and the focus returns to where it was", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();
  const search = page.getByRole("button", { name: "Search" });
  await search.focus();
  await page.keyboard.press("Control+k");
  await page.keyboard.type("sta");
  const dialog = page.getByRole("dialog", { name: "Search" });
  await expect(dialog.getByRole("group", { name: "Tables" })).toBeVisible();
  // The first Escape clears the text, as in any search field; the second closes the palette.
  await page.keyboard.press("Escape");
  await expect(dialog.getByRole("group", { name: "Tables" })).toBeHidden();
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(search).toBeFocused();
});

for (const width of [320, 768, 1280]) {
  test(`the results page at ${String(width)} px: no sideways page scroll, names on one line`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/search?q=sta&env=prod");
    await expect(page.getByRole("region", { name: "Columns · 100+" })).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "the page").toBeLessThanOrEqual(SUB_PIXEL);
    const wrapping = await page
      .locator(".list .row-name")
      .evaluateAll(
        (names) => names.filter((name) => getComputedStyle(name).whiteSpace !== "nowrap").length,
      );
    expect(wrapping).toBe(0);
  });
}
