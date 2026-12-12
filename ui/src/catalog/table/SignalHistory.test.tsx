import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { HealthSignalPageOut } from "../../api/history";
import { renderShell } from "../../test/render";
import type { FakeAnswer, FakeRoute } from "../../test/server";
import { historySignal, SIGNAL_HISTORY, SIGNALS_PATH } from "../../test/table";

/** The fact table's Health tab. */
const TAB = "/catalog/prod/gold.sales/fact_sales/health";

/**
 * Opens the Health tab, the signal history answered by `answer`.
 *
 * @param answer - The route of the signal history.
 * @returns The rendered shell and the fake server.
 */
function tabWith(answer: FakeRoute) {
  return renderShell(TAB, { routes: { [`GET ${SIGNALS_PATH}`]: answer } });
}

/**
 * The section under a heading of the tab, once it is shown.
 *
 * @param name - The heading's text.
 * @returns The section.
 */
async function section(name: string): Promise<HTMLElement> {
  const heading = await screen.findByRole("heading", { level: 2, name });
  return heading.closest("section") as HTMLElement;
}

/**
 * The cells of the rows under an element, as text; a time as its relative words.
 *
 * @param holder - The element that holds the list.
 * @returns One array of cell texts per body row.
 */
function rows(holder: HTMLElement): string[][] {
  return [...holder.querySelectorAll("tbody tr")].map((row) =>
    [...row.querySelectorAll("td")].map(
      (cell) => cell.querySelector("time")?.textContent ?? cell.textContent,
    ),
  );
}

/**
 * A page of the signal history.
 *
 * @param overrides - The fields that differ from the fact table's history.
 * @returns The page.
 */
function page(overrides: Partial<HealthSignalPageOut>): HealthSignalPageOut {
  return { ...SIGNAL_HISTORY, ...overrides };
}

/**
 * The paths of the signal history the page asked for.
 *
 * @param sent - What the fake server was sent.
 * @returns The paths.
 */
function historyPaths(sent: readonly { readonly path: string }[]): string[] {
  return sent.map((request) => request.path).filter((path) => path.startsWith(SIGNALS_PATH));
}

/** An older observation, which a second page brings: a volume within its band. */
const OLDER = historySignal({
  id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1f99",
  snapshot_id: "4790",
  observed_at: "2026-11-06T06:06:00Z",
  observed: { added: 1010, total: 47_200 },
  band: { low: 900, high: 1100 },
});

describe("SignalHistory", () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: Date.parse("2026-11-13T09:30:00Z"), toFake: ["Date"] });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("lists recent signals with time, value, usual value and outcome", async () => {
    const { server } = tabWith({ status: 200, body: SIGNAL_HISTORY });

    const history = await section("Signal history");
    const region = await within(history).findByRole("region", { name: "Recent signals" });
    expect([...region.querySelectorAll("thead th")].map((head) => head.textContent)).toEqual([
      "Recorded",
      "Signal",
      "Column",
      "Value",
      "Usual value",
      "Outcome",
    ]);
    expect(rows(region)).toEqual([
      [
        "3 hours ago",
        "Volume",
        "Whole table",
        "120 rows added, 48,120 in total",
        "900 to 1,100 rows added",
        "Fired",
      ],
      [
        "1 day ago",
        "Freshness",
        "Whole table",
        "54 minutes since the last write",
        "up to 24 hours",
        "Within its band",
      ],
      [
        "3 days ago",
        "Empty values",
        "customer_email",
        "2 of 1,000 values empty",
        "No usual band yet",
        "Not judged yet: too little history",
      ],
    ]);
    const glyphs = [...region.querySelectorAll("tbody tr")].map(
      (row) => row.querySelector(".status-glyph")?.getAttribute("class") ?? null,
    );
    expect(glyphs).toEqual([
      "status-glyph status-glyph-failed",
      "status-glyph status-glyph-succeeded",
      null,
    ]);
    expect(within(history).queryByRole("button", { name: "Show more" })).toBeNull();
    expect(historyPaths(server.sent)).toEqual([`${SIGNALS_PATH}?limit=50`]);
  });

  it("places the history directly after the Signals panel", async () => {
    tabWith({ status: 200, body: SIGNAL_HISTORY });

    const signals = await section("Signals");
    expect(signals.nextElementSibling).toBe(await section("Signal history"));
  });

  it("keeps values a mask or filter hides hidden", async () => {
    const hidden = historySignal({
      state: "fired",
      observed: null,
      band: null,
      alert: null,
      values_hidden: true,
    });
    tabWith({ status: 200, body: page({ items: [hidden] }) });

    const history = await section("Signal history");
    const region = await within(history).findByRole("region", { name: "Recent signals" });
    expect(rows(region)[0]?.slice(3)).toEqual(["Hidden for you", "Hidden for you", "Fired"]);
    // A warning that fired shows the warning's glyph.
    expect(region.querySelector(".status-glyph")).toHaveClass("status-glyph-warning");
  });

  it("says None when a signal observed nothing", async () => {
    const empty = historySignal({ signal: "range", column: "amount", observed: null, band: null });
    tabWith({ status: 200, body: page({ items: [empty] }) });

    const region = await within(await section("Signal history")).findByRole("region", {
      name: "Recent signals",
    });
    expect(rows(region)[0]?.slice(1, 5)).toEqual(["Range", "amount", "None", "No usual band yet"]);
  });

  it("names a signal and an outcome the interface does not know by the server's words", async () => {
    const strange = historySignal({ signal: "skew", state: "drifted" });
    tabWith({ status: 200, body: page({ items: [strange] }) });

    const region = await within(await section("Signal history")).findByRole("region", {
      name: "Recent signals",
    });
    const [cells] = rows(region);
    expect([cells?.[1], cells?.[5]]).toEqual(["skew", "drifted"]);
  });

  it("reads the next page with Show more", async () => {
    const { server, user } = tabWith((request) => ({
      status: 200,
      body: request.path.includes("cursor=")
        ? page({ items: [OLDER], next_cursor: null })
        : page({ next_cursor: "page-2" }),
    }));
    const history = await section("Signal history");
    await within(history).findByRole("region", { name: "Recent signals" });

    await user.click(within(history).getByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(rows(history)).toHaveLength(4);
    });
    expect(rows(history)[3]).toEqual([
      "7 days ago",
      "Volume",
      "Whole table",
      "1,010 rows added, 47,200 in total",
      "900 to 1,100 rows added",
      "Within its band",
    ]);
    const fourth = history.querySelectorAll("tbody tr")[3];
    await waitFor(() => {
      expect(fourth).toHaveFocus();
    });
    expect(within(history).queryByRole("button", { name: "Show more" })).toBeNull();
    expect(historyPaths(server.sent)).toEqual([
      `${SIGNALS_PATH}?limit=50`,
      `${SIGNALS_PATH}?limit=50&cursor=page-2`,
    ]);
  });

  it("puts the focus on the heading when Show more brings no row and no more", async () => {
    const { user } = tabWith((request) => ({
      status: 200,
      body: request.path.includes("cursor=")
        ? page({ items: [], next_cursor: null })
        : page({ next_cursor: "page-2" }),
    }));
    const history = await section("Signal history");
    await within(history).findByRole("region", { name: "Recent signals" });

    await user.click(within(history).getByRole("button", { name: "Show more" }));

    const heading = within(history).getByRole("heading", { name: "Signal history" });
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
    expect(rows(history)).toHaveLength(3);
    expect(within(history).queryByRole("button", { name: "Show more" })).toBeNull();
    expect(within(history).queryByText(/No signal has been recorded/)).toBeNull();
  });

  it("keeps the focus on Show more when a page brings no row but more remain", async () => {
    const { server, user } = tabWith((request) => ({
      status: 200,
      body: request.path.includes("cursor=page-3")
        ? page({ items: [OLDER], next_cursor: null })
        : request.path.includes("cursor=page-2")
          ? page({ items: [], next_cursor: "page-3" })
          : page({ next_cursor: "page-2" }),
    }));
    const history = await section("Signal history");
    await within(history).findByRole("region", { name: "Recent signals" });

    await user.click(within(history).getByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(historyPaths(server.sent)).toHaveLength(2);
    });
    const button = await within(history).findByRole("button", { name: "Show more" });
    await waitFor(() => {
      expect(button).not.toHaveAttribute("aria-disabled");
    });
    expect(button).toHaveFocus();
    expect(rows(history)).toHaveLength(3);

    await user.click(button);

    await waitFor(() => {
      expect(history.querySelectorAll("tbody tr")[3]).toHaveFocus();
    });
  });

  it("offers Show more, not the empty sentence, for an empty page with more to read", async () => {
    const { user } = tabWith((request) => ({
      status: 200,
      body: request.path.includes("cursor=")
        ? page({ items: [OLDER], next_cursor: null })
        : page({ items: [], next_cursor: "page-2" }),
    }));
    const history = await section("Signal history");
    const more = await within(history).findByRole("button", { name: "Show more" });
    expect(within(history).queryByText(/No signal has been recorded/)).toBeNull();
    expect(within(history).queryByRole("region")).toBeNull();

    await user.click(more);

    await waitFor(() => {
      expect(rows(history)).toHaveLength(1);
    });
    await waitFor(() => {
      expect(history.querySelector("tbody tr")).toHaveFocus();
    });
  });

  it("says when no signal was recorded in the window", async () => {
    tabWith({ status: 200, body: page({ items: [], next_cursor: null }) });

    const history = await section("Signal history");
    expect(
      await within(history).findByText("No signal has been recorded for this table lately."),
    ).toBeVisible();
    expect(within(history).queryByRole("region")).toBeNull();
    expect(within(history).queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("fails inside its panel only", async () => {
    let calls = 0;
    const { user } = tabWith(() => {
      calls += 1;
      return calls === 1
        ? { status: 500, body: { detail: "The health store broke." } }
        : { status: 200, body: SIGNAL_HISTORY };
    });

    const history = await section("Signal history");
    expect(await within(history).findByRole("alert")).toHaveTextContent("The health store broke.");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(
      within(await section("Checks")).getByText("gold.sales.fact_sales/unique_sale_id"),
    ).toBeVisible();
    expect(within(await section("Signals")).getByText("Within its band")).toBeVisible();
    expect(within(history).queryByRole("region")).toBeNull();

    await user.click(within(history).getByRole("button", { name: "Try again" }));

    expect(
      await within(history).findByRole("region", { name: "Recent signals" }),
    ).toBeInTheDocument();
    expect(rows(history)).toHaveLength(3);
    expect(within(history).queryByRole("alert")).toBeNull();
    expect(within(history).getByRole("heading", { name: "Signal history" })).toHaveFocus();
  });

  it("says why a later page could not be read, and reads it again with Try again", async () => {
    let calls = 0;
    const { user } = tabWith((request) => {
      if (!request.path.includes("cursor=")) {
        return { status: 200, body: page({ next_cursor: "page-2" }) };
      }
      calls += 1;
      return calls === 1
        ? { status: 502, body: { detail: "The catalog store did not answer." } }
        : { status: 200, body: page({ items: [OLDER], next_cursor: null }) };
    });
    const history = await section("Signal history");
    await within(history).findByRole("region", { name: "Recent signals" });

    await user.click(within(history).getByRole("button", { name: "Show more" }));

    expect(await within(history).findByRole("alert")).toHaveTextContent(
      "The catalog store did not answer.",
    );
    await waitFor(() => {
      expect(within(history).getByRole("heading", { name: "Signal history" })).toHaveFocus();
    });
    expect(rows(history)).toHaveLength(3);
    expect(within(history).queryByRole("button", { name: "Show more" })).toBeNull();

    await user.click(within(history).getByRole("button", { name: "Try again" }));

    await waitFor(() => {
      expect(rows(history)).toHaveLength(4);
    });
    await waitFor(() => {
      expect(history.querySelectorAll("tbody tr")[3]).toHaveFocus();
    });
    expect(within(history).queryByRole("alert")).toBeNull();
  });

  it("keeps the focus on the heading when Try again brings no row but more remain", async () => {
    let calls = 0;
    const { user } = tabWith((request) => {
      if (!request.path.includes("cursor=")) {
        return { status: 200, body: page({ next_cursor: "page-2" }) };
      }
      calls += 1;
      return calls === 1
        ? { status: 502, body: { detail: "The catalog store did not answer." } }
        : { status: 200, body: page({ items: [], next_cursor: "page-3" }) };
    });
    const history = await section("Signal history");
    await within(history).findByRole("region", { name: "Recent signals" });
    await user.click(within(history).getByRole("button", { name: "Show more" }));
    await within(history).findByRole("alert");

    await user.click(within(history).getByRole("button", { name: "Try again" }));

    const more = await within(history).findByRole("button", { name: "Show more" });
    await waitFor(() => {
      expect(more).not.toHaveAttribute("aria-disabled");
    });
    expect(within(history).getByRole("heading", { name: "Signal history" })).toHaveFocus();
    expect(document.activeElement).not.toBe(document.body);
    expect(rows(history)).toHaveLength(3);
    expect(within(history).queryByRole("alert")).toBeNull();
  });

  it("says why a reader the server refuses cannot see the history, with no Try again", async () => {
    tabWith({ status: 403, body: { detail: "Permission denied: READ_TABLE on fact_sales." } });

    const history = await section("Signal history");
    expect(
      await within(history).findByText(
        "You cannot see this table's signal history. Ask an administrator for read access to the table.",
      ),
    ).toBeVisible();
    expect(within(history).queryByRole("button", { name: "Try again" })).toBeNull();
    expect(within(history).queryByRole("alert")).toBeNull();
    expect(within(history).queryByText(/Permission denied/)).toBeNull();
  });

  it("says why when a later page is refused, the focus on the heading", async () => {
    const { user } = tabWith((request) =>
      request.path.includes("cursor=")
        ? { status: 403, body: { detail: "Permission denied: READ_TABLE on fact_sales." } }
        : { status: 200, body: page({ next_cursor: "page-2" }) },
    );
    const history = await section("Signal history");
    await within(history).findByRole("region", { name: "Recent signals" });

    await user.click(within(history).getByRole("button", { name: "Show more" }));

    expect(
      await within(history).findByText(
        "You cannot see this table's signal history. Ask an administrator for read access to the table.",
      ),
    ).toBeVisible();
    await waitFor(() => {
      expect(within(history).getByRole("heading", { name: "Signal history" })).toHaveFocus();
    });
    expect(within(history).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says it reads until the first page arrives", async () => {
    let answer: (route: FakeAnswer) => void = () => undefined;
    tabWith(
      () =>
        new Promise<FakeAnswer>((resolve) => {
          answer = resolve;
        }),
    );

    const history = await section("Signal history");
    expect(await within(history).findByRole("status")).toHaveTextContent(
      "Reading the signal history…",
    );
    answer({ status: 200, body: SIGNAL_HISTORY });
    expect(
      await within(history).findByRole("region", { name: "Recent signals" }),
    ).toBeInTheDocument();
  });
});
