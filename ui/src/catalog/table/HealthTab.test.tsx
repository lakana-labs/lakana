import { screen, waitFor, within } from "@testing-library/react";
import i18next from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { renderShell } from "../../test/render";
import { BUSY_ANSWER, BUSY_WORDS, type FakeServer } from "../../test/server";
import {
  CHECKS_PATH,
  checkResult,
  DRIFT_SIGNAL,
  health,
  HISTORY_CHECK,
  COMPACTION,
  MAINTENANCE,
  PROFILE_LIST,
  PROFILES_PATH,
  READERS,
  signalResult,
  table,
  TABLE_PATH,
  tableProfile,
} from "../../test/table";
import { sortBy, sortState } from "../../test/sorting";
import { firedLines } from "./health";

const PAGE = "/catalog/prod/gold.sales/fact_sales";
const TAB = `${PAGE}/health`;
const HEALTH_ROUTE = `GET ${TABLE_PATH}/health`;
const READER = { name: "kim.schulz", admin: false } as const;

/**
 * The section under a heading of the tab, once the health has arrived.
 *
 * @param name - The heading's text.
 * @returns The section.
 */
async function section(name: string): Promise<HTMLElement> {
  const heading = await screen.findByRole("heading", { level: 2, name });
  return heading.closest("section") as HTMLElement;
}

/**
 * The cells of a table's rows, as text.
 *
 * @param within_ - The element that holds the table.
 * @returns One array of cell texts per body row.
 */
function rows(within_: HTMLElement): string[][] {
  return [...within_.querySelectorAll("tbody tr")].map((row) =>
    [...row.querySelectorAll("td, th")].map(
      // A time's absolute form depends on the time zone; its relative form does not.
      (cell) => cell.querySelector("time")?.textContent ?? cell.textContent,
    ),
  );
}

/**
 * The health paths the page asked for.
 *
 * @param server - The fake server.
 * @returns The paths.
 */
function healthPaths(server: FakeServer): string[] {
  return server.sent
    .map((request) => request.path)
    .filter((path) => path.split("?")[0]?.endsWith("/health"));
}

describe("HealthTab", () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: Date.parse("2026-11-13T09:30:00Z"), toFake: ["Date"] });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks an administrator for the readers", async () => {
    const { server } = renderShell(TAB);

    await section("Readers");
    expect(healthPaths(server)).toEqual([`${TABLE_PATH}/health?days=7`]);
  });

  it("asks everyone else without readers, and never shows a name even if the server sent one", async () => {
    const { server } = renderShell(TAB, {
      me: READER,
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ readers: READERS }) } },
    });

    const readers = await section("Readers");
    expect(healthPaths(server)).toEqual([`${TABLE_PATH}/health?days=7&readers=false`]);
    expect(server.sent.some((request) => request.path.includes("readers=true"))).toBe(false);
    expect(within(readers).getByText("3 people read it in the last 7 days.")).toBeVisible();
    expect(screen.queryByText("kim.schulz")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "ana.nowak" })).not.toBeInTheDocument();
  });

  it("lists every check with its result, failing rows and when it finished", async () => {
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({
            checks: [
              checkResult(),
              checkResult({
                name: "gold.sales.fact_sales/amount_positive",
                outcome: "failed",
                failing_rows: 4,
              }),
              checkResult({
                name: "gold.sales.fact_sales/fresh_daily",
                outcome: "warned",
                failing_rows: 1,
              }),
              checkResult({
                name: "gold.sales.fact_sales/store_exists",
                outcome: "errored",
                error: "Timed out.",
              }),
            ],
          }),
        },
      },
    });

    const checks = await section("Checks");
    expect(rows(checks)).toEqual([
      ["gold.sales.fact_sales/unique_sale_id", "Passed", "Not counted", "1 day ago", "›"],
      ["gold.sales.fact_sales/amount_positive", "Failed", "4", "1 day ago", "›"],
      ["gold.sales.fact_sales/fresh_daily", "Warned", "1", "1 day ago", "›"],
      [
        "gold.sales.fact_sales/store_exists",
        "Could not runTimed out.",
        "Not counted",
        "1 day ago",
        "›",
      ],
    ]);
    const glyphs = [...checks.querySelectorAll("tbody .status-glyph")].map((glyph) =>
      glyph.getAttribute("class"),
    );
    expect(glyphs).toEqual([
      "status-glyph status-glyph-succeeded",
      "status-glyph status-glyph-failed",
      "status-glyph status-glyph-warning",
      "status-glyph status-glyph-failed",
    ]);
  });

  it("lets a long check name break between its parts", async () => {
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ checks: [checkResult({ name: HISTORY_CHECK })] }),
        },
      },
    });

    const link = within(await section("Checks")).getByRole("link", { name: HISTORY_CHECK });
    // A break is offered after each `.`, `_` and `/` of `gold.sales.fact_sales/unique_sale_id`.
    expect(link.querySelectorAll("wbr")).toHaveLength(6);
  });

  it("opens a check's history from its row", async () => {
    const { router, server, user } = renderShell(`${TAB}?checks=name`, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ checks: [checkResult({ name: HISTORY_CHECK })] }),
        },
      },
    });
    const checks = await section("Checks");
    const link = within(checks).getByRole("link", { name: HISTORY_CHECK });
    expect(link).toHaveAttribute(
      "href",
      `${TAB}?checks=name&check=${encodeURIComponent(HISTORY_CHECK)}`,
    );

    await user.click(link);

    const dialog = await screen.findByRole("dialog", { name: `History of ${HISTORY_CHECK}` });
    await within(dialog).findByRole("region", { name: "Results of the check" });
    expect(new URLSearchParams(router.state.location.search).get("check")).toBe(HISTORY_CHECK);
    expect(new URLSearchParams(router.state.location.search).get("checks")).toBe("name");
    expect(server.sent.filter((request) => request.path.startsWith(CHECKS_PATH))).toHaveLength(1);

    await user.click(within(dialog).getByRole("button", { name: "Close dialog" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(router.state.location.search).toBe("?checks=name");
    await waitFor(() => {
      expect(link).toHaveFocus();
    });
  });

  it("puts the focus on the check's row after closing a history a shared link opened", async () => {
    const { router, user } = renderShell(`${TAB}?check=${encodeURIComponent(HISTORY_CHECK)}`, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ checks: [checkResult({ name: HISTORY_CHECK })] }),
        },
      },
    });
    const dialog = await screen.findByRole("dialog", { name: `History of ${HISTORY_CHECK}` });

    await user.keyboard("{Escape}");

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(dialog).not.toBeInTheDocument();
    expect(router.state.location.search).toBe("");
    await waitFor(() => {
      expect(screen.getByRole("link", { name: HISTORY_CHECK })).toHaveFocus();
    });
  });

  it("opens no history for a check the table does not have", async () => {
    const { server } = renderShell(`${TAB}?check=gold.sales.fact_sales%2Fgone`);

    await section("Checks");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(server.sent.filter((request) => request.path.startsWith(CHECKS_PATH))).toEqual([]);
  });

  it("no longer sends people to the terminal for the history", async () => {
    renderShell(TAB);

    const checks = await section("Checks");
    expect(within(checks).queryByText(/lakana check list/)).toBeNull();
    expect(screen.queryByText(/lakana check list/)).toBeNull();
    expect(within(checks).queryByRole("button", { name: "Copy command" })).toBeNull();
  });

  it("sorts the checks, the signals and the readers by their columns", async () => {
    const { user } = renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({
            checks: [
              checkResult(),
              checkResult({
                name: "gold.sales.fact_sales/amount_positive",
                outcome: "failed",
                failing_rows: 4,
              }),
              checkResult({
                name: "gold.sales.fact_sales/fresh_daily",
                outcome: "warned",
                failing_rows: 1,
              }),
              checkResult({
                name: "gold.sales.fact_sales/z_newer",
                outcome: "deferred",
                failing_rows: null,
              }),
            ],
            readers: READERS,
            signals: [
              signalResult(),
              signalResult({
                id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1002",
                signal: "null_rate",
                column: "customer_email",
                last_fired_at: "2026-11-12T06:06:00Z",
              }),
              // A newer server's signal, state and effect sort by the words it sent.
              signalResult({
                id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1003",
                signal: "skew",
                state: "settling",
                effect: "page",
              }),
            ],
          }),
        },
      },
    });

    const checks = await section("Checks");
    await sortBy(user, checks, "Check");
    expect(rows(checks).map((row) => row[0])).toEqual([
      "gold.sales.fact_sales/amount_positive",
      "gold.sales.fact_sales/fresh_daily",
      "gold.sales.fact_sales/unique_sale_id",
      "gold.sales.fact_sales/z_newer",
    ]);
    await sortBy(user, checks, "Failing rows");
    expect(sortState(checks, "Failing rows")).toBe("descending");
    expect(
      rows(checks)
        .map((row) => row[2])
        .slice(0, 2),
    ).toEqual(["4", "1"]);
    await sortBy(user, checks, "Result");
    expect(rows(checks).map((row) => row[0])).toEqual([
      "gold.sales.fact_sales/z_newer",
      "gold.sales.fact_sales/amount_positive",
      "gold.sales.fact_sales/unique_sale_id",
      "gold.sales.fact_sales/fresh_daily",
    ]);
    await sortBy(user, checks, "Finished");

    const signals = await section("Signals");
    await sortBy(user, signals, "Column");
    expect(rows(signals).map((row) => row[1])).toEqual([
      "Whole table",
      "Whole table",
      "customer_email",
    ]);
    await sortBy(user, signals, "Last fired");
    expect(rows(signals).map((row) => row[1])[0]).toBe("customer_email");
    await sortBy(user, signals, "Signal");
    await sortBy(user, signals, "State");
    await sortBy(user, signals, "Effect");
    expect(within(signals).queryByRole("button", { name: "Observed" })).toBeNull();

    const readers = await section("Readers");
    await sortBy(user, readers, "Person");
    expect(rows(readers).map((row) => row[0])).toEqual(["ana.nowak", "kim.schulz"]);
    await sortBy(user, readers, "Reads");
    expect(rows(readers).map((row) => row[0])).toEqual(["kim.schulz", "ana.nowak"]);
    await sortBy(user, readers, "Last read");
    expect(sortState(readers, "Last read")).toBe("descending");
  });

  it("marks an invisible character in a check's name", async () => {
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ checks: [checkResult({ name: "unique\u202Eid" })] }),
        },
      },
    });

    const checks = await section("Checks");
    expect(within(checks).getByText("U+202E")).toHaveClass("char-mark");
    expect(checks.textContent).not.toContain("\u202E");
  });

  it("says how many reference checks are not shown", async () => {
    renderShell(TAB, {
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ hidden_checks: 2 }) } },
    });

    expect(
      within(await section("Checks")).getByText(
        "2 reference checks are not shown: their target is a table you may not read.",
      ),
    ).toBeVisible();
  });

  it("says when no check has run", async () => {
    renderShell(TAB, {
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ checks: [] }) } },
    });

    const checks = await section("Checks");
    expect(within(checks).getByText("No check has run on this table yet.")).toBeVisible();
    expect(within(checks).queryByRole("table")).not.toBeInTheDocument();
  });

  it("lists every signal with state, observed value, usual band, effect and last fired", async () => {
    const fired = signalResult({
      state: "fired",
      effect: "block",
      observed: { rows: 120 },
      band: { low: 900, high: 1100 },
      alert: "Rows written fell to 120, below the usual 900 to 1,100.",
      last_fired_at: "2026-11-12T06:06:00Z",
    });
    const quiet = signalResult({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1002",
      signal: "null_rate",
      column: "customer_email",
      observed: { rate: 0.01, columns: ["a", "b"] },
      band: null,
      effect: "warn",
      last_fired_at: null,
    });
    const answer = health({ signals: [fired, quiet] });
    renderShell(TAB, { routes: { [HEALTH_ROUTE]: { status: 200, body: answer } } });

    const signals = await section("Signals");
    expect(rows(signals)).toEqual([
      [
        "Volume",
        "Whole table",
        "Fired",
        "rows 120",
        "900 to 1,100 rows added",
        "Blocks publication",
        "1 day ago",
        // Only a drift signal has a profile to open.
        "",
      ],
      [
        "Empty values",
        "customer_email",
        "Within its band",
        'rate 0.01, columns ["a","b"]',
        "No usual band yet",
        "Warns",
        "–Never",
        "",
      ],
    ]);
    const sentence = firedLines(health({ checks: [], signals: [fired] }), i18next.t)[0]?.sentence;
    expect(sentence).toBe("Rows written fell to 120, below the usual 900 to 1,100.");
    expect(within(signals).getByText(sentence as string)).toBeVisible();
  });

  it("names a signal, a state and an effect the interface does not know by the server's words", async () => {
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({
            signals: [
              signalResult({
                id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1011",
                signal: "skew",
                state: "paused",
                effect: "notify",
                observed: null,
              }),
              signalResult({
                id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1012",
                signal: "freshness",
                state: "no_history",
                effect: "off",
                observed: { source: "history", seconds: 90000 },
              }),
              signalResult({
                id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1013",
                signal: "schema",
                state: "no_metrics",
              }),
              signalResult({
                id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1014",
                signal: "range",
                column: "amount",
                state: "off",
              }),
            ],
          }),
        },
      },
    });

    const cells = rows(await section("Signals")).map((row) => row.slice(0, 6));
    expect(cells).toEqual([
      ["skew", "Whole table", "paused", "None", "No usual band yet", "notify"],
      [
        "Freshness",
        "Whole table",
        "Not judged yet: too little history",
        "25 hours since the last write",
        "No usual band yet",
        "Off",
      ],
      [
        "Columns",
        "Whole table",
        "Not judged: no figures recorded",
        "None",
        "No usual band yet",
        "Warns",
      ],
      ["Range", "amount", "Off", "None", "No usual band yet", "Warns"],
    ]);
  });

  it("words a drift signal and its observed values", async () => {
    const shifted = signalResult({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1021",
      signal: "drift",
      column: "amount",
      state: "fired",
      observed: { measure: "psi", psi: 0.3127, null_rate: 0, kind: "number", median: 42.1 },
      band: { threshold: 0.2, null_rate: 0, kind: "number", median: 18.5 },
      alert: "gold.orders: drift of amount: median 42.10, usually 18.50",
    });
    const mix = signalResult({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1022",
      signal: "drift",
      column: "country",
      state: "ok",
      observed: {
        measure: "psi",
        psi: 0.01,
        null_rate: 0,
        kind: "category",
        top: "SE",
        share: 0.61,
      },
      band: { threshold: 0.2, null_rate: 0, kind: "category", top: "SE", share: 0.6 },
    });
    const nulls = signalResult({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1023",
      signal: "drift",
      column: "email",
      state: "ok",
      observed: { measure: "null_rate", psi: null, null_rate: 0.34, kind: "other" },
      band: { threshold: 0.2, null_rate: 0.02, null_rate_shift: 0.1, kind: "other" },
    });
    const retyped = signalResult({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1024",
      signal: "drift",
      column: "zip",
      state: "no_metrics",
      observed: { reason: "retyped", null_rate: 0, kind: "category" },
      band: null,
    });
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ signals: [shifted, mix, nulls, retyped] }),
        },
      },
    });

    const cells = rows(await section("Signals")).map((row) => row.slice(0, 5));
    expect(cells).toEqual([
      ["Drift", "amount", "Fired", "PSI 0.31, median 42.1", "alerts from PSI 0.20, median 18.5"],
      [
        "Drift",
        "country",
        "Within its band",
        "PSI 0.01, most common SE (61.0 %)",
        "alerts from PSI 0.20, most common SE (60.0 %)",
      ],
      ["Drift", "email", "Within its band", "34.0 % empty", "alerts from 10.0 points, 2.0 % empty"],
      [
        "Drift",
        "zip",
        "Not judged: no figures recorded",
        "The column changed type",
        "No usual band yet",
      ],
    ]);
  });

  it("opens a drift row's column profile with the profiled snapshots", async () => {
    const { router, server, user } = renderShell(`${TAB}?signals=column`, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ signals: [signalResult(), DRIFT_SIGNAL] }),
        },
        [`GET ${PROFILES_PATH}`]: { status: 200, body: PROFILE_LIST },
        [`GET ${PROFILES_PATH}/4823`]: { status: 200, body: tableProfile("4823", 42.1) },
        [`GET ${PROFILES_PATH}/4822`]: { status: 200, body: tableProfile("4822", 18.5) },
      },
    });
    const signals = await section("Signals");
    // Only a drift row has a profile to show.
    expect(within(signals).getAllByRole("link", { name: /^Show profile/ })).toHaveLength(1);
    const link = within(signals).getByRole("link", { name: "Show profile of amount" });
    expect(link).toHaveTextContent("Show profile");
    expect(link).toHaveAttribute("href", `${TAB}?signals=column&profile=amount`);

    await user.click(link);

    const dialog = await screen.findByRole("dialog", { name: "Profile of amount" });
    expect(
      await within(dialog).findByRole("heading", { level: 3, name: "Profiled snapshots" }),
    ).toBeVisible();
    await within(dialog).findByRole("heading", { level: 3, name: "Reference: snapshot 4822" });
    expect(new URLSearchParams(router.state.location.search).get("profile")).toBe("amount");
    expect(
      server.sent
        .filter((request) => request.path.startsWith(PROFILES_PATH))
        .map((r) => r.path)
        .sort(),
    ).toEqual([`${PROFILES_PATH}/4822`, `${PROFILES_PATH}/4823`, `${PROFILES_PATH}?limit=50`]);

    await user.click(within(dialog).getByRole("button", { name: "Close dialog" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(router.state.location.search).toBe("?signals=column");
    await waitFor(() => {
      expect(link).toHaveFocus();
    });
  });

  it("opens no profile for a column without a drift signal", async () => {
    const { server } = renderShell(`${TAB}?profile=customer_email`, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({
            signals: [
              signalResult({ signal: "null_rate", column: "customer_email" }),
              // A drift signal names its column; one without has no profile to show.
              signalResult({ id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1031", signal: "drift" }),
              DRIFT_SIGNAL,
            ],
          }),
        },
      },
    });

    const signals = await section("Signals");
    expect(within(signals).getAllByRole("link", { name: /^Show profile/ })).toHaveLength(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(server.sent.filter((request) => request.path.startsWith(PROFILES_PATH))).toEqual([]);
  });

  it("says when a signal's values are hidden for you", async () => {
    const hidden = signalResult({ state: "fired", values_hidden: true });
    renderShell(TAB, {
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ signals: [hidden] }) } },
    });

    const signals = await section("Signals");
    const [cells] = rows(signals);
    expect(cells?.slice(3, 5)).toEqual(["Hidden for you", "Hidden for you"]);
    expect(
      within(signals).getByText(
        "The number of rows written is outside its usual band. Its values are hidden for you.",
      ),
    ).toBeVisible();
  });

  it("says when no signal watches the table, and when it is not judged yet", async () => {
    renderShell(TAB, {
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ checks: [], signals: [] }) } },
    });

    expect(
      within(await section("Signals")).getByText("No signal watches this table yet."),
    ).toBeVisible();
    expect(screen.getByText("Not judged yet: the table has no checks or signals.")).toBeVisible();
  });

  it("shows the last maintenance", async () => {
    renderShell(TAB, {
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ last_maintenance: MAINTENANCE }) } },
    });

    const maintenance = await section("Last maintenance");
    const facts = [...maintenance.querySelectorAll("dt")].map((term) => [
      term.textContent,
      term.nextElementSibling?.querySelector("time")?.textContent ??
        term.nextElementSibling?.textContent,
    ]);
    expect(facts).toEqual([
      ["Finished", "1 day ago"],
      ["Status", "Complete"],
      ["Snapshots expired", "14"],
      ["Files deleted", "37 (48.2 MB)"],
      ["Tags of failed checks removed", "1"],
    ]);
  });

  it("says a stopped maintenance stopped, and when there was none", async () => {
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ last_maintenance: { ...MAINTENANCE, status: "stopped" } }),
        },
      },
    });

    expect(
      within(await section("Last maintenance")).getByText("Stopped at a safe point"),
    ).toBeVisible();
  });

  it("shows a maintenance status it does not know as sent", async () => {
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({ last_maintenance: { ...MAINTENANCE, status: "paused" as never } }),
        },
      },
    });

    expect(within(await section("Last maintenance")).getByText("paused")).toBeVisible();
  });

  it("says when no maintenance changed the table", async () => {
    renderShell(TAB);

    expect(
      within(await section("Last maintenance")).getByText(
        "No maintenance has changed this table yet.",
      ),
    ).toBeVisible();
  });

  /**
   * The facts of the last compaction as the tab shows them.
   *
   * @param last - The compaction the server answers.
   * @returns Each fact's name and answer.
   */
  async function compactionFacts(last: typeof COMPACTION) {
    renderShell(TAB, {
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ last_compaction: last }) } },
    });
    const compaction = await section("Last compaction");
    return [...compaction.querySelectorAll("dt")].map((term) => [
      term.textContent,
      term.nextElementSibling?.querySelector("time")?.textContent ??
        term.nextElementSibling?.textContent,
    ]);
  }

  it("shows the last compaction", async () => {
    expect(await compactionFacts(COMPACTION)).toEqual([
      ["Finished", "1 day ago"],
      ["Status", "Complete"],
      ["Files", "1,200 small files became 3"],
      ["Size", "96.4 MB became 48.2 MB"],
    ]);
  });

  it("shows why a compaction merged nothing", async () => {
    const note = "Left as they are, because each takes more memory than a whole new file may.";
    const nothing = { files_before: 0, files_after: 0, bytes_before: 0, bytes_after: 0, note };
    expect(await compactionFacts({ ...COMPACTION, ...nothing })).toEqual([
      ["Finished", "1 day ago"],
      ["Status", "Complete"],
      ["Files", "No files were merged"],
      ["Note", note],
    ]);
  });

  it.each([
    ["gave_way", "Gave way to something else; run it again later"],
    ["stopped", "Stopped at its time limit; run it again to go on"],
    ["failed", "Failed; what it merged before that stays merged"],
    ["paused", "paused"],
  ])("says what the status %s of a compaction means", async (status, words) => {
    const facts = await compactionFacts({ ...COMPACTION, status: status as never });
    expect(facts[1]).toEqual(["Status", words]);
  });

  it("says when no compaction has run", async () => {
    renderShell(TAB);
    expect(
      within(await section("Last compaction")).getByText(
        "No compaction of this table has ended yet.",
      ),
    ).toBeVisible();
  });

  it("names the readers with links for an administrator", async () => {
    renderShell(TAB);

    const readers = await section("Readers");
    expect(within(readers).getByRole("link", { name: "kim.schulz" })).toHaveAttribute(
      "href",
      "/settings/access/people/kim.schulz",
    );
    expect(rows(readers)).toEqual([
      ["kim.schulz", "4 reads", "2 hours ago"],
      ["ana.nowak", "1 read", "1 day ago"],
    ]);
    expect(
      within(readers).getByText("Seeing who read the table is recorded in the audit log."),
    ).toBeVisible();
  });

  it("marks an invisible character in a reader's name", async () => {
    renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: {
          status: 200,
          body: health({
            readers: [
              { principal: "kim\u202Eschulz", read_count: 4, last_read_at: "2026-11-13T07:30:00Z" },
            ],
          }),
        },
      },
    });

    const readers = await section("Readers");
    expect(within(readers).getByText("U+202E")).toHaveClass("char-mark");
    expect(within(readers).getByRole("link")).toHaveAttribute(
      "href",
      "/settings/access/people/kim%E2%80%AEschulz",
    );
  });

  it("says nobody read the table to an administrator when nobody did", async () => {
    renderShell(TAB, {
      routes: { [HEALTH_ROUTE]: { status: 200, body: health({ readers: [] }) } },
    });

    expect(
      within(await section("Readers")).getByText("Nobody read the table in the last 7 days."),
    ).toBeVisible();
  });

  it("counts the readers without names for everyone else", async () => {
    renderShell(TAB, {
      me: READER,
      routes: { [`GET ${TABLE_PATH}`]: { status: 200, body: table({ readers_7d: 1 }) } },
    });

    const readers = await section("Readers");
    expect(within(readers).getByText("1 person read it in the last 7 days.")).toBeVisible();
    expect(within(readers).queryByRole("link")).not.toBeInTheDocument();
    expect(within(readers).queryByText(/audit log/)).not.toBeInTheDocument();
  });

  it("counts the readers for an administrator when the server sends no names", async () => {
    renderShell(TAB, { routes: { [HEALTH_ROUTE]: { status: 200, body: health() } } });

    expect(
      within(await section("Readers")).getByText("3 people read it in the last 7 days."),
    ).toBeVisible();
  });

  it("focuses Readers when opened from Readers ›", async () => {
    const { user, router } = renderShell(PAGE);

    await user.click(await screen.findByRole("link", { name: "Readers ›" }));

    const heading = await screen.findByRole("heading", { level: 2, name: "Readers" });
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
    expect(router.state.location.pathname).toBe(TAB);
    expect(router.state.location.hash).toBe("#readers");
    expect(heading.closest("section")).toHaveAttribute("id", "readers");
  });

  it("leaves the focus where it is when opened without #readers", async () => {
    renderShell(TAB);

    const heading = await screen.findByRole("heading", { level: 2, name: "Readers" });
    expect(heading).not.toHaveFocus();
  });

  it("says the server is busy, and does not take that for a read it could not record", async () => {
    const { server } = renderShell(TAB, { routes: { [HEALTH_ROUTE]: BUSY_ANSWER } });

    expect(await screen.findByText(BUSY_WORDS)).toBeVisible();
    expect(server.sent.filter((request) => request.path.includes("readers=false"))).toEqual([]);
  });

  it("shows the rest of the health when the readers cannot be shown, and says why", async () => {
    const { server } = renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: (request) =>
          request.path.includes("readers=false")
            ? {
                status: 200,
                body: health({
                  checks: [checkResult({ name: "gold.sales.fact_sales/amount_positive" })],
                }),
              }
            : {
                status: 503,
                body: {
                  detail:
                    "The readers are not shown because reading them could not be recorded (OperationalError). Try again.",
                },
              },
      },
    });

    const readers = await section("Readers");
    expect(
      within(readers).getByText(
        "Who read the table cannot be shown: seeing it could not be recorded in the audit log. Open the tab again in a moment; if it keeps failing, ask an administrator to check the server.",
      ),
    ).toBeVisible();
    expect(within(readers).getByText("3 people read it in the last 7 days.")).toBeVisible();
    expect(
      within(await section("Checks")).getByText("gold.sales.fact_sales/amount_positive"),
    ).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(healthPaths(server)).toEqual([
      `${TABLE_PATH}/health?days=7`,
      `${TABLE_PATH}/health?days=7&readers=false`,
    ]);
  });

  it("names the cause and offers Try again when health cannot be read", async () => {
    let calls = 0;
    const { user } = renderShell(TAB, {
      routes: {
        [HEALTH_ROUTE]: () => {
          calls += 1;
          return calls === 1
            ? { status: 500, body: { detail: "The health store broke." } }
            : { status: 200, body: health({ readers: READERS }) };
        },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("The health store broke.");
    expect(calls).toBe(1);

    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("link", { name: "kim.schulz" })).toBeVisible();
    expect(document.activeElement).not.toBe(document.body);
  });
});
