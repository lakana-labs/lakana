import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { CheckResultPageOut } from "../../api/history";
import { renderShell } from "../../test/render";
import type { FakeRoute } from "../../test/server";
import {
  CHECK_HISTORY,
  CHECKS_PATH,
  checkResult,
  health,
  HISTORY_CHECK,
  historyResult,
  TABLE_PATH,
} from "../../test/table";

/** The Health tab with the history of the fact table's `unique_sale_id` open. */
const PAGE = `/catalog/prod/gold.sales/fact_sales/health?check=${encodeURIComponent(HISTORY_CHECK)}`;

/** The dialog's name. */
const TITLE = `History of ${HISTORY_CHECK}`;

/**
 * Opens the dialog, the check results answered by `answer`.
 *
 * @param answer - The route of the check results.
 * @returns The dialog, the fake server and the user.
 */
async function dialogWith(answer: FakeRoute) {
  const shell = renderShell(PAGE, {
    routes: {
      [`GET ${TABLE_PATH}/health`]: {
        status: 200,
        body: health({ checks: [checkResult({ name: HISTORY_CHECK })] }),
      },
      [`GET ${CHECKS_PATH}`]: answer,
    },
  });
  const dialog = await screen.findByRole("dialog", { name: TITLE });
  return { ...shell, dialog };
}

/**
 * The cells of the dialog's rows, as text; a time as its relative words.
 *
 * @param dialog - The dialog.
 * @returns One array of cell texts per body row.
 */
function rows(dialog: HTMLElement): string[][] {
  return [...dialog.querySelectorAll("tbody tr")].map((row) =>
    [...row.querySelectorAll("td")].map(
      (cell) => cell.querySelector("time")?.textContent ?? cell.textContent,
    ),
  );
}

/**
 * A page of results.
 *
 * @param overrides - The fields that differ from the check's history.
 * @returns The page.
 */
function page(overrides: Partial<CheckResultPageOut>): CheckResultPageOut {
  return { ...CHECK_HISTORY, ...overrides };
}

describe("CheckHistoryDialog", () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: Date.parse("2026-11-13T09:30:00Z"), toFake: ["Date"] });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("lists the check's results newest first, each run a link", async () => {
    const { dialog } = await dialogWith({ status: 200, body: CHECK_HISTORY });

    const region = await within(dialog).findByRole("region", { name: "Results of the check" });
    expect(rows(region)).toEqual([
      ["1 day ago", "Passed", "0", "Run 5b1f0c52", "›"],
      ["2 days ago", "Failed", "12", "Run 6c2a1d63", "›"],
      [
        "3 days ago",
        "Could not runThe table could not be read.",
        "Not counted",
        "Run 7d3b2e74",
        "›",
      ],
    ]);
    const links = within(region).getAllByRole("link");
    expect(links.map((link) => link.getAttribute("href"))).toEqual(
      CHECK_HISTORY.items.map((item) => `/jobs/prod/runs/${item.run_id}`),
    );
    const glyphs = [...region.querySelectorAll("tbody .status-glyph")].map((glyph) =>
      glyph.getAttribute("class"),
    );
    expect(glyphs).toEqual([
      "status-glyph status-glyph-succeeded",
      "status-glyph status-glyph-failed",
      "status-glyph status-glyph-failed",
    ]);
    expect(region.querySelector("tbody td:nth-child(3)")).toHaveClass("number");
    expect(within(dialog).queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("reads the next page with Show more", async () => {
    const older = historyResult({
      run_id: "0a9e8d7c-6b5a-4f3e-2d1c-0b9a8f7e6d5c",
      outcome: "warned",
      failing_rows: 2,
      finished_at: "2026-11-09T06:05:00Z",
    });
    const { dialog, server, user } = await dialogWith((request) => ({
      status: 200,
      body: request.path.includes("cursor=")
        ? page({ items: [older], next_cursor: null })
        : page({ next_cursor: "page-2" }),
    }));
    await within(dialog).findByRole("region", { name: "Results of the check" });

    await user.click(within(dialog).getByRole("button", { name: "Show more" }));

    const fourth = await within(dialog).findByRole("link", { name: "Run 0a9e8d7c" });
    await waitFor(() => {
      expect(fourth).toHaveFocus();
    });
    expect(rows(dialog)).toHaveLength(4);
    expect(rows(dialog)[3]?.slice(1, 3)).toEqual(["Warned", "2"]);
    expect(within(dialog).queryByRole("button", { name: "Show more" })).toBeNull();
    const asked = server.sent
      .map((request) => request.path)
      .filter((path) => path.startsWith(CHECKS_PATH));
    expect(asked).toHaveLength(2);
    const query = new URLSearchParams(asked[1]?.split("?")[1]);
    expect([query.get("table"), query.get("check"), query.get("cursor")]).toEqual([
      "gold.sales.fact_sales",
      HISTORY_CHECK,
      "page-2",
    ]);
  });

  it("says why a later page could not be read, and reads it again with Try again", async () => {
    let calls = 0;
    const { dialog, user } = await dialogWith((request) => {
      if (!request.path.includes("cursor=")) {
        return { status: 200, body: page({ next_cursor: "page-2" }) };
      }
      calls += 1;
      return calls === 1
        ? { status: 500, body: { detail: "The catalog store broke." } }
        : { status: 200, body: page({ items: [historyResult({ run_id: "f".repeat(36) })] }) };
    });
    await within(dialog).findByRole("region", { name: "Results of the check" });

    await user.click(within(dialog).getByRole("button", { name: "Show more" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The catalog store broke.");
    const title = within(dialog).getByRole("heading", { name: TITLE });
    await waitFor(() => {
      expect(title).toHaveFocus();
    });
    expect(rows(dialog)).toHaveLength(3);
    expect(within(dialog).queryByRole("button", { name: "Show more" })).toBeNull();
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    const fourth = await within(dialog).findByRole("link", { name: "Run ffffffff" });
    await waitFor(() => {
      expect(fourth).toHaveFocus();
    });
    expect(within(dialog).queryByRole("alert")).toBeNull();
  });

  it("puts the focus on the title when Show more brings no result and no more", async () => {
    const { dialog, user } = await dialogWith((request) => ({
      status: 200,
      body: request.path.includes("cursor=")
        ? page({ items: [], next_cursor: null })
        : page({ next_cursor: "page-2" }),
    }));
    await within(dialog).findByRole("region", { name: "Results of the check" });

    await user.click(within(dialog).getByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(within(dialog).queryByRole("button", { name: "Show more" })).toBeNull();
    });
    await waitFor(() => {
      expect(within(dialog).getByRole("heading", { name: TITLE })).toHaveFocus();
    });
    expect(rows(dialog)).toHaveLength(3);
    expect(within(dialog).queryByText("This check has no results yet.")).toBeNull();
  });

  it("keeps the focus on Show more when a page brings no result but more remain", async () => {
    const { dialog, server, user } = await dialogWith((request) => ({
      status: 200,
      body: request.path.includes("cursor=page-2")
        ? page({ items: [], next_cursor: "page-3" })
        : page({ next_cursor: "page-2" }),
    }));
    await within(dialog).findByRole("region", { name: "Results of the check" });

    await user.click(within(dialog).getByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(server.sent.filter((request) => request.path.startsWith(CHECKS_PATH))).toHaveLength(2);
    });
    const button = await within(dialog).findByRole("button", { name: "Show more" });
    await waitFor(() => {
      expect(button).not.toHaveAttribute("aria-disabled");
    });
    expect(button).toHaveFocus();
  });

  it("puts the focus on the title when a later page is refused", async () => {
    const { dialog, user } = await dialogWith((request) =>
      request.path.includes("cursor=")
        ? { status: 403, body: { detail: "Permission denied: READ_ENVIRONMENT on prod." } }
        : { status: 200, body: page({ next_cursor: "page-2" }) },
    );
    await within(dialog).findByRole("region", { name: "Results of the check" });

    await user.click(within(dialog).getByRole("button", { name: "Show more" }));

    expect(await within(dialog).findByText(/You cannot see this check's history/)).toBeVisible();
    await waitFor(() => {
      expect(within(dialog).getByRole("heading", { name: TITLE })).toHaveFocus();
    });
  });

  it("counts the results left out for the reader", async () => {
    const { dialog } = await dialogWith({ status: 200, body: page({ hidden: 2 }) });

    expect(
      await within(dialog).findByText(
        "2 results are not shown: they check a table you may not read.",
      ),
    ).toBeVisible();
  });

  it("says why a reader without the environment's rights cannot see the history", async () => {
    const { dialog } = await dialogWith({
      status: 403,
      body: { detail: "Permission denied: READ_ENVIRONMENT on prod." },
    });

    expect(
      await within(dialog).findByText(
        "You cannot see this check's history: it is kept with the runs of the environment prod, which you may not read. Ask an administrator for read access to prod.",
      ),
    ).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
    expect(within(dialog).queryByRole("alert")).toBeNull();
    expect(within(dialog).queryByText(/Permission denied/)).toBeNull();
    expect(within(dialog).queryByRole("region")).toBeNull();
  });

  it("says why the history could not be read, and reads it again with Try again", async () => {
    let calls = 0;
    const { dialog, user } = await dialogWith(() => {
      calls += 1;
      return calls === 1
        ? { status: 503, body: { detail: "The server is busy." } }
        : { status: 200, body: CHECK_HISTORY };
    });

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The server is busy.");
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    // Try again gives way to the results: the title keeps the focus, not the page's body.
    expect(within(dialog).getByRole("heading", { name: TITLE })).toHaveFocus();

    expect(
      await within(dialog).findByRole("region", { name: "Results of the check" }),
    ).toBeVisible();
    expect(calls).toBe(2);
  });

  it("says when the check has no results yet", async () => {
    const { dialog } = await dialogWith({
      status: 200,
      body: page({ items: [], next_cursor: null }),
    });

    expect(await within(dialog).findByText("This check has no results yet.")).toBeVisible();
    expect(within(dialog).queryByRole("region")).toBeNull();
  });

  it("says that it reads until the first page arrives", async () => {
    let answer: (value: { status: number; body: unknown }) => void = () => undefined;
    const { dialog } = await dialogWith(
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );

    expect(within(dialog).getByRole("status")).toHaveTextContent("Reading the check's results…");
    answer({ status: 200, body: CHECK_HISTORY });
    expect(
      await within(dialog).findByRole("region", { name: "Results of the check" }),
    ).toBeVisible();
  });

  it("closes with Close, by dropping the check from the address", async () => {
    const { dialog, router, user } = await dialogWith({ status: 200, body: CHECK_HISTORY });

    await user.click(within(dialog).getByRole("button", { name: "Close" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(router.state.location.search).toBe("");
  });
});
