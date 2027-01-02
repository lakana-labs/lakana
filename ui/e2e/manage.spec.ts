import { expect, type Locator, type Page, test } from "@playwright/test";

import {
  addAdminPasskey,
  MANAGE_STUBBED,
  ORIGIN,
  stubGitOwned,
  stubManagement,
  stubStepUpDrop,
} from "./manage";
import { consoleErrors, tabTo, TABLE_PATH, violations } from "./session";
import { listPage } from "./listPage";

const KEY = "lakana.preferences";
const TABLE = "/catalog/prod/gold.sales/fact_sales";
const DELETE_TABLE = `DELETE ${TABLE_PATH}`;

/** The three lists the catalog adds, with the region each shows once it has read its rows. */
const VIEWS = [
  ["dropped", "Dropped tables"],
  ["expiring", "Expiring tables"],
  ["orphans", "Orphans"],
] as const;

/**
 * Opens the table's page and waits for its heading and the Actions button.
 *
 * @param page - The page.
 * @param tab - The tab's path after the table; Overview by default.
 * @returns The Actions button.
 */
async function openTable(page: Page, tab = ""): Promise<Locator> {
  await page.goto(`${TABLE}${tab}`);
  await expect(page.getByRole("heading", { level: 1, name: "fact_sales" })).toBeVisible();
  const actions = page.getByRole("button", { name: "Actions" });
  await expect(actions).toBeVisible();
  return actions;
}

/**
 * Opens one of the catalog's views of `prod` and waits for its region.
 *
 * @param page - The page.
 * @param view - The view and its region's name.
 * @param extra - More of the address's query, such as `&ns=gold.sales`.
 */
async function openView(page: Page, view: (typeof VIEWS)[number], extra = ""): Promise<void> {
  await page.goto(`/catalog?env=prod${extra}&view=${view[0]}`);
  await expect(page.getByRole("heading", { level: 1, name: "Catalog" })).toBeVisible();
  await expect(page.getByRole("region", { name: view[1] })).toBeVisible();
}

/**
 * Opens a menu item of the Actions menu.
 *
 * @param page - The page.
 * @param item - The item's name.
 */
async function chooseAction(page: Page, item: string): Promise<void> {
  await page.getByRole("button", { name: "Actions" }).click();
  await page.getByRole("menuitem", { name: item }).click();
}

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

for (const theme of ["light", "dark"] as const) {
  test.describe(`table actions and views, ${theme}`, () => {
    test.beforeEach(async ({ page }) => {
      await stubManagement(page);
      await page.addInitScript(
        ([key, value]) => {
          if (window.localStorage.getItem(key ?? "") === null) {
            window.localStorage.setItem(key ?? "", value ?? "");
          }
        },
        [KEY, JSON.stringify({ theme, language: "en" })],
      );
    });

    test("axe finds nothing on the open menu, each dialog, each view and the References tab", async ({
      page,
    }) => {
      const actions = await openTable(page);
      await actions.click();
      await expect(page.getByRole("menu")).toBeVisible();
      expect(await violations(page), "the Actions menu").toEqual([]);
      await page.keyboard.press("Escape");

      await chooseAction(page, "Drop…");
      const drop = page.getByRole("dialog", { name: "Drop gold.sales.fact_sales?" });
      await expect(drop.getByRole("button", { name: "Drop the table" })).toBeEnabled();
      expect(await violations(page), "the Drop dialog").toEqual([]);
      await drop.getByRole("button", { name: "Cancel" }).click();

      await chooseAction(page, "Maintain now…");
      const maintain = page.getByRole("dialog", { name: "Maintain gold.sales.fact_sales now" });
      await expect(maintain.getByRole("textbox", { name: /Keep snapshots younger/ })).toBeVisible();
      expect(await violations(page), "the Maintain now form").toEqual([]);
      await maintain.getByRole("button", { name: "Maintain now" }).click();
      await expect(maintain.getByText("Maintenance is queued as query q-77.")).toBeVisible();
      expect(await violations(page), "the queued maintenance").toEqual([]);
      await maintain.getByRole("button", { name: "Close", exact: true }).click();

      await chooseAction(page, "Compact…");
      const compact = page.getByRole("dialog", { name: "Compact gold.sales.fact_sales" });
      await expect(compact.getByRole("checkbox", { name: /Dry run/ })).toBeVisible();
      expect(await violations(page), "the Compact question").toEqual([]);
      await compact.getByRole("button", { name: "Compact", exact: true }).click();
      await expect(compact.getByText("The compaction is queued as query q-77.")).toBeVisible();
      expect(await violations(page), "the queued compaction").toEqual([]);
      await compact.getByRole("button", { name: "Close", exact: true }).click();

      await chooseAction(page, "Retention…");
      const retention = page.getByRole("dialog", { name: "Retention of gold.sales.fact_sales" });
      await expect(retention.getByText(/30 days after its last activity/)).toBeVisible();
      expect(await violations(page), "the Retention form").toEqual([]);
      await page.keyboard.press("Escape");
      await expect(retention).toBeHidden();

      for (const view of VIEWS) {
        await openView(page, view);
        expect(await violations(page), `the ${view[0]} view`).toEqual([]);
      }
      await openView(page, VIEWS[0]);
      await page.getByRole("button", { name: "Undrop gold.sales.fact_returns" }).click();
      await expect(page.getByRole("status").filter({ hasText: "Restored" })).toBeVisible();
      expect(await violations(page), "the Dropped view after an Undrop").toEqual([]);

      await openTable(page, "/references");
      await expect(
        page.getByRole("heading", { level: 2, name: "This table references" }),
      ).toBeVisible();
      expect(await violations(page), "the References tab").toEqual([]);
    });

    test("axe finds nothing on the open menu and the Rebuild dialog of a table git defines", async ({
      page,
    }) => {
      await stubGitOwned(page);
      const actions = await openTable(page);
      await actions.click();
      await expect(page.getByRole("menuitem", { name: "Drop…" })).toHaveAttribute(
        "aria-disabled",
        "true",
      );
      expect(await violations(page), "the open menu of a git-owned table").toEqual([]);
      await page.keyboard.press("Escape");

      await chooseAction(page, "Rebuild from git…");
      const dialog = page.getByRole("dialog", {
        name: "Rebuild gold.sales.fact_sales from git?",
      });
      await expect(dialog.getByRole("textbox", { name: /Why it is rebuilt/ })).toBeVisible();
      expect(await violations(page), "the Rebuild dialog").toEqual([]);
      await dialog.getByRole("textbox", { name: /Why it is rebuilt/ }).fill("a bad load");
      await dialog.getByRole("button", { name: "Rebuild" }).click();
      await expect(dialog.getByText(/queued run run-42 of analytics/)).toBeVisible();
      expect(await violations(page), "the rebuilt dialog").toEqual([]);
    });

    test("the menu, each dialog and each view work by keyboard alone; focus returns to Actions or lands on the result line", async ({
      page,
    }) => {
      test.skip(theme === "dark", "light only: behaviour, not colour");
      const actions = await openTable(page);
      for (const [item, title] of [
        ["Maintain now…", "Maintain gold.sales.fact_sales now"],
        ["Compact…", "Compact gold.sales.fact_sales"],
        ["Retention…", "Retention of gold.sales.fact_sales"],
        ["Drop…", "Drop gold.sales.fact_sales?"],
      ] as const) {
        await tabTo(page, actions);
        await page.keyboard.press("Enter");
        const entry = page.getByRole("menuitem", { name: item });
        await expect(entry).toBeVisible();
        for (let step = 0; step < 4; step += 1) {
          if (await entry.evaluate((node) => node === document.activeElement)) {
            break;
          }
          await page.keyboard.press("ArrowDown");
        }
        await expect(entry).toBeFocused();
        await page.keyboard.press("Enter");
        const dialog = page.getByRole("dialog", { name: title });
        await expect(dialog).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(dialog).toBeHidden();
        await expect(actions).toBeFocused();
      }

      await page.goto("/catalog?env=prod");
      const views = page.getByRole("navigation", { name: "Views of the catalog" });
      await expect(views).toBeVisible();
      await tabTo(page, views.getByRole("link", { name: "Dropped" }));
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(/view=dropped/);
      await expect(page.getByRole("region", { name: "Dropped tables" })).toBeVisible();
      await tabTo(page, page.getByRole("button", { name: "Undrop gold.sales.fact_returns" }));
      await page.keyboard.press("Enter");
      const result = page.locator(".catalog-result", { hasText: "Restored" });
      await expect(result).toContainText("Restored gold.sales.fact_returns.");
      await expect(result).toBeFocused();

      await tabTo(page, views.getByRole("link", { name: "Expiring" }));
      await page.keyboard.press("Enter");
      await expect(page.getByRole("region", { name: "Expiring tables" })).toBeVisible();
      await tabTo(page, views.getByRole("link", { name: "Orphans" }));
      await page.keyboard.press("Enter");
      await expect(page.getByRole("region", { name: "Orphans" })).toBeVisible();
      await tabTo(page, page.getByRole("button", { name: "Drop silver.clean" }));
      await page.keyboard.press("Enter");
      const dialog = page.getByRole("dialog", { name: "Drop silver.clean?" });
      await expect(dialog).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
    });

    test("a git-owned table shows Drop disabled with its sentence, and a screen reader hears it on opening", async ({
      page,
    }) => {
      test.skip(theme === "dark", "light only: behaviour, not colour");
      await stubGitOwned(page);
      const actions = await openTable(page);
      await actions.click();
      const menu = page.getByRole("menu");
      await expect(menu).toBeVisible();
      const note = await menu.getAttribute("aria-describedby");
      expect(note, "the menu is described").not.toBeNull();
      const sentence = page.locator(`[id="${note ?? ""}"]`);
      await expect(sentence).toContainText("models/gold/fact_sales.sql");
      await expect(sentence).toContainText("Remove it there and deploy");
      await expect(page.getByRole("menuitem", { name: "Drop…" })).toHaveAttribute(
        "aria-disabled",
        "true",
      );
      await expect(page.getByRole("menuitem", { name: "Rebuild from git…" })).toBeVisible();
    });

    test("no horizontal scroll at 320 px in each view; the lists scroll in their own focusable region", async ({
      page,
    }) => {
      await page.setViewportSize({ width: 320, height: 640 });
      for (const view of VIEWS) {
        await openView(page, view);
        expect(await sidewaysOverflow(page), `the ${view[0]} view`).toBeLessThanOrEqual(0);
        const region = page.getByRole("region", { name: view[1] });
        await expect(region).toHaveAttribute("tabindex", "0");
        const sizes = await region.evaluate((node) => [node.scrollWidth, node.clientWidth]);
        expect(sizes[0], `${view[0]} scrolls in its region`).toBeGreaterThan(sizes[1] ?? 0);
        expect(await violations(page), `the ${view[0]} view at 320 px`).toEqual([]);
      }
      await openTable(page, "/references");
      await expect(page.getByRole("heading", { level: 2, name: "Referenced by" })).toBeVisible();
      expect(await sidewaysOverflow(page), "References").toBeLessThanOrEqual(0);
      expect(await violations(page), "References at 320 px").toEqual([]);
    });

    test("the views ask only for stubbed routes and log no console error", async ({ page }) => {
      test.skip(theme === "dark", "light only: behaviour, not colour");
      const errors = consoleErrors(page);
      const requests: string[] = [];
      page.on("request", (request) => requests.push(request.url()));

      await openTable(page);
      await chooseAction(page, "Maintain now…");
      await expect(page.getByRole("dialog", { name: /Maintain/ })).toBeVisible();
      await page.keyboard.press("Escape");
      await chooseAction(page, "Retention…");
      await expect(page.getByText(/30 days after its last activity/)).toBeVisible();
      await page.keyboard.press("Escape");
      for (const view of VIEWS) {
        await openView(page, view, view[0] === "dropped" ? "&ns=gold.sales" : "");
      }
      await openTable(page, "/references");
      await expect(
        page.getByRole("heading", { level: 2, name: "This table references" }),
      ).toBeVisible();
      await page.waitForLoadState("networkidle");

      const api = requests
        .filter((url) => url.includes("/api/"))
        .map((url) => new URL(url).pathname);
      expect(api.length).toBeGreaterThan(0);
      expect(api.filter((path) => !MANAGE_STUBBED.includes(path))).toEqual([]);
      expect(errors).toEqual([]);
    });

    test("Back and Forward move between the views, keeping the place", async ({ page }) => {
      test.skip(theme === "dark", "light only: behaviour, not colour");
      await page.goto("/catalog?env=prod&ns=gold.sales");
      const views = page.getByRole("navigation", { name: "Views of the catalog" });
      await expect(views).toBeVisible();
      await views.getByRole("link", { name: "Dropped" }).click();
      await expect(page).toHaveURL(/env=prod&ns=gold\.sales&view=dropped/);
      await expect(page.getByRole("region", { name: "Dropped tables" })).toBeVisible();
      await views.getByRole("link", { name: "Expiring" }).click();
      await expect(page).toHaveURL(/env=prod&ns=gold\.sales&view=expiring/);
      await expect(page.getByRole("region", { name: "Expiring tables" })).toBeVisible();
      await views.getByRole("link", { name: "Orphans" }).click();
      await expect(page.getByRole("region", { name: "Orphans" })).toBeVisible();

      await page.goBack();
      await expect(page).toHaveURL(/view=expiring/);
      await expect(page.getByRole("region", { name: "Expiring tables" })).toBeVisible();
      await page.goBack();
      await expect(page).toHaveURL(/view=dropped/);
      await expect(page.getByRole("region", { name: "Dropped tables" })).toBeVisible();
      await page.goBack();
      await expect(page).toHaveURL(/\/catalog\?env=prod&ns=gold\.sales$/);
      await page.goForward();
      await expect(page).toHaveURL(/view=dropped/);
      await page.goForward();
      await page.goForward();
      await expect(page).toHaveURL(/view=orphans/);
      await expect(page.getByRole("region", { name: "Orphans" })).toBeVisible();
    });
  });
}

/**
 * Whether the pointer reaches an element at its centre, rather than something laid over it.
 *
 * @param locator - The element.
 * @returns True when the element, or something inside it, is the topmost there.
 */
function reachable(locator: Locator): Promise<boolean> {
  return locator.evaluate((element) => {
    const box = element.getBoundingClientRect();
    const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    return hit !== null && element.contains(hit);
  });
}

for (const theme of ["light", "dark"] as const) {
  test(`only a name that is a link is drawn in the accent, ${theme}`, async ({ page }) => {
    await stubManagement(page);
    await page.addInitScript(
      ([key, value]) => {
        window.localStorage.setItem(key ?? "", value ?? "");
      },
      [KEY, JSON.stringify({ theme, language: "en" })],
    );
    await openView(page, VIEWS[0], "&ns=gold.sales");
    const colours = await page.evaluate(() => {
      const style = getComputedStyle(document.documentElement);
      const probe = document.createElement("span");
      document.body.append(probe);
      const resolve = (token: string): string => {
        probe.style.color = style.getPropertyValue(token);
        return getComputedStyle(probe).color;
      };
      const name = document.querySelector("span.row-name");
      const result = {
        text: resolve("--color-text"),
        accent: resolve("--color-accent"),
        name: name === null ? "" : getComputedStyle(name).color,
      };
      probe.remove();
      return result;
    });
    expect(colours.name, "a dropped table's name").toBe(colours.text);

    await openView(page, VIEWS[1]);
    const link = page.getByRole("region", { name: "Expiring tables" }).locator("a.row-name");
    await expect(link.first()).toHaveCSS("color", colours.accent);
  });
}

test.describe("the views' times and links under the pointer", () => {
  test.beforeEach(async ({ page }) => {
    await stubManagement(page);
  });

  test("Dropped and Expiring show the exact time on hover: the pointer reaches each time", async ({
    page,
  }) => {
    await openView(page, VIEWS[0], "&ns=gold.sales");
    const dropped = page.getByRole("region", { name: "Dropped tables" }).locator("time");
    await expect(dropped).toHaveCount(4);
    for (const time of await dropped.all()) {
      await expect(time).toHaveAttribute("title", /\d/);
      expect(await reachable(time), await time.innerText()).toBe(true);
    }

    await openView(page, VIEWS[1]);
    const expiring = page.getByRole("region", { name: "Expiring tables" }).locator("time");
    await expect(expiring).toHaveCount(1);
    await expect(expiring).toHaveAttribute("title", /\d/);
    expect(await reachable(expiring), "the expiry").toBe(true);
    // A click on the time still opens the table, like the rest of the row.
    await expiring.click();
    await expect(page).toHaveURL(/\/catalog\/prod\/gold\/late_arrival$/);
  });

  test("at 320 px a row's button keeps its label on one line in Dropped and Orphans", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    // Long names take the width a short label needs, as real tables' names do.
    await page.route(
      (url) => url.pathname === "/api/v1/environments/prod/namespaces/gold.sales/dropped-tables",
      (route) =>
        route.fulfill({
          json: listPage([
            {
              name: "station_ranking_by_region_and_hour_of_day",
              namespace: "gold.sales",
              uuid: "9a41c0de-7b62-4f5d-8c3a-1e0f9b7d2a42",
              kind: "TABLE",
              dropped_at: "2026-11-15T09:30:00Z",
              purge_after: "2026-11-22T09:30:00Z",
              restorable: true,
              actions: ["undrop"],
            },
          ]),
        }),
    );
    await page.route(
      (url) => url.pathname === "/api/v1/environments/prod/orphans",
      (route) =>
        route.fulfill({
          json: {
            items: [
              {
                repository: "analytics_warehouse_models",
                table: "silver.station_ranking_by_region_and_hour_of_day",
                kind: "TABLE",
                exists: true,
                actions: ["drop"],
              },
            ],
            hidden: 0,
            next_cursor: null,
          },
        }),
    );
    for (const [view, extra] of [
      [VIEWS[0], "&ns=gold.sales"],
      [VIEWS[2], ""],
    ] as const) {
      await openView(page, view, extra);
      // The rows' buttons; a column's header may wrap, as any header does.
      const buttons = page
        .getByRole("region", { name: view[1] })
        .locator("tbody")
        .getByRole("button");
      await expect(buttons.first()).toBeVisible();
      for (const button of await buttons.all()) {
        // The label's text boxes, by the top of their line: one top is one line.
        const lines = await button.evaluate((element) => {
          const range = document.createRange();
          range.selectNodeContents(element);
          const tops = new Set(
            [...range.getClientRects()]
              .filter((rect) => rect.width > 0 && rect.height > 0)
              .map((rect) => Math.round(rect.top)),
          );
          return tops.size;
        });
        expect(lines, await button.innerText()).toBe(1);
      }
    }
  });

  test("Restore it from Dropped on an orphan opens the Dropped view of its namespace", async ({
    page,
  }) => {
    await openView(page, VIEWS[2]);
    const restore = page.getByRole("link", { name: /gold\.sales\.fact_returns/ });
    expect(await reachable(restore), "the link").toBe(true);
    await restore.click();
    await expect(page).toHaveURL(/env=prod&ns=gold\.sales&view=dropped/);
    await expect(page.getByRole("region", { name: "Dropped tables" })).toBeVisible();
    await expect(page.getByText("Tables dropped from gold.sales.")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Undrop gold.sales.fact_returns" }),
    ).toBeVisible();
  });
});

test.describe("Drop with the passkey in real Chromium", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "the virtual authenticator is CDP");

  test("Drop asks for the passkey touch, sends again and lands on Dropped with the table", async ({
    page,
    context,
  }) => {
    await stubManagement(page);
    await addAdminPasskey(context, page);
    const sent = await stubStepUpDrop(page);

    await page.goto(`${ORIGIN}${TABLE}`);
    await chooseAction(page, "Drop…");
    const dialog = page.getByRole("dialog", { name: "Drop gold.sales.fact_sales?" });
    await dialog.getByRole("button", { name: "Drop the table" }).click();

    await expect(page).toHaveURL(`${ORIGIN}/catalog?env=prod&ns=gold.sales&view=dropped`);
    await expect(page.getByText("Dropped gold.sales.fact_sales.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Undrop gold.sales.fact_sales" })).toBeVisible();
    expect(sent).toEqual([
      DELETE_TABLE,
      "POST /api/v1/sign-in/step-up/options",
      "POST /api/v1/sign-in/step-up",
      DELETE_TABLE,
    ]);
  });
});
