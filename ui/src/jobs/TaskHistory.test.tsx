import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it } from "vitest";

import type { TaskHistoryEntryOut } from "../api/jobs";
import {
  aHistoryEntry,
  aJobRun,
  aTask,
  aTaskLog,
  EARLIER_RUN_ID,
  JOB_RUN_ID,
  preloadJobsScreen,
} from "../test/jobs";
import { renderShell } from "../test/render";
import type { FakeAnswer, FakeRoute } from "../test/server";

const RUN = `/api/v1/environments/prod/runs/${JOB_RUN_ID}`;
const LOG = `${RUN}/tasks/gold.sales/log`;
const HISTORY = "/api/v1/environments/prod/jobs/nightly_sales/tasks/gold.sales/attempts";
const PAGE = `/jobs/prod/runs/${JOB_RUN_ID}/tasks/gold.sales`;
const HEADING = "History of this task";

/** A run before the earlier one, which a second page brings. */
const OLDEST_RUN_ID = "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9";

/** This run's second attempt, which failed. */
const THIS_FAILED = aHistoryEntry({
  run_id: JOB_RUN_ID,
  attempt: 2,
  status: "failed",
  started_at: "2026-11-17T01:00:31Z",
  finished_at: "2026-11-17T01:01:13Z",
  duration_seconds: 42,
  peak_memory_bytes: 412_000_000,
  cpu_seconds: 23,
  bytes_read: 81_000_000,
  engine_version: "2.0.1",
  lakana_version: "0.26.0",
  failure_code: "build_failed",
});

/** This run's first attempt, which timed out. */
const THIS_TIMED_OUT = aHistoryEntry({
  run_id: JOB_RUN_ID,
  attempt: 1,
  status: "timed_out",
  started_at: "2026-11-17T01:00:05Z",
  finished_at: "2026-11-17T01:00:29Z",
  duration_seconds: 24,
  peak_memory_bytes: 398_000_000,
  cpu_seconds: 19,
  bytes_read: 64_000_000,
  engine_version: "2.0.1",
  lakana_version: "0.26.0",
  failure_code: "timeout",
});

/** The earlier run's only attempt, which succeeded. */
const EARLIER = aHistoryEntry();

/** The oldest run's attempt, which a second page brings. */
const OLDEST = aHistoryEntry({
  run_id: OLDEST_RUN_ID,
  attempt: 1,
  status: "succeeded",
  started_at: "2026-11-15T01:00:03Z",
  finished_at: "2026-11-15T01:00:57Z",
  duration_seconds: 54,
  peak_memory_bytes: 287_000_000,
  cpu_seconds: 15,
  bytes_read: 69_000_000,
  engine_version: "2.0.1",
  lakana_version: "0.26.0",
});

/**
 * A page of the history, shaped as the server answers it.
 *
 * @param attempts - The attempts on the page.
 * @param next - The next page's cursor.
 * @returns The answer.
 */
function page(attempts: readonly TaskHistoryEntryOut[], next: string | null = null): FakeAnswer {
  return { status: 200, body: { items: attempts, next_cursor: next } };
}

/**
 * Opens the task page of `gold.sales` in a run of `nightly_sales`, the history answered by
 * `history`.
 *
 * @param history - The route of the history.
 * @returns The rendered shell and the fake server.
 */
function open(history: FakeRoute) {
  return renderShell(PAGE, {
    routes: {
      [`GET ${RUN}`]: {
        status: 200,
        body: aJobRun({ status: "failed", tasks: [aTask({ asset: "gold.sales" })] }),
      },
      [`GET ${LOG}`]: { status: 200, body: aTaskLog() },
      [`GET ${HISTORY}`]: history,
    },
  });
}

/**
 * The paths of the history the page asked for.
 *
 * @param sent - What the fake server was sent.
 * @returns The paths.
 */
function historyPaths(sent: readonly { readonly path: string }[]): string[] {
  return sent.map((request) => request.path).filter((path) => path.startsWith(HISTORY));
}

/**
 * The history's table, once it is shown.
 *
 * @returns The table.
 */
async function table(): Promise<HTMLElement> {
  const region = await screen.findByRole("region", { name: "History of gold.sales" });
  return within(region).getByRole("table");
}

/**
 * The body rows of a table.
 *
 * @param holder - The table.
 * @returns The rows.
 */
const rows = (holder: HTMLElement): HTMLElement[] => within(holder).getAllByRole("row").slice(1);

/**
 * The cells of a row as text; a time as its relative words.
 *
 * @param row - The row.
 * @returns The texts.
 */
const cells = (row: HTMLElement): (string | null)[] =>
  within(row)
    .getAllByRole("cell")
    .map((cell) => cell.querySelector("time")?.textContent ?? cell.textContent);

beforeAll(preloadJobsScreen);

describe("TaskHistory", () => {
  it("lists the task's attempts across runs, newest first, each opening its task page", async () => {
    const { server } = open(page([THIS_FAILED, THIS_TIMED_OUT, EARLIER]));

    const list = await table();
    expect(list).toHaveClass("list");
    expect(list).not.toHaveClass("list-static");
    expect(
      within(list)
        .getAllByRole("columnheader")
        .map((header) => header.textContent),
    ).toEqual([
      "Run",
      "Attempt",
      "Outcome",
      "Duration",
      "Peak memory",
      "Processor time",
      "Bytes read",
      "Versions",
      "Open",
    ]);
    const [first, second, third] = rows(list) as [HTMLElement, HTMLElement, HTMLElement];
    expect(rows(list)).toHaveLength(3);
    expect(cells(first).slice(1, 4)).toEqual(["2", "Failed", "42 s"]);
    expect(cells(second).slice(1, 4)).toEqual(["1", "Timed out", "24 s"]);
    expect(cells(third).slice(1, 4)).toEqual(["1", "Succeeded", "41 s"]);
    expect(within(third).getByRole("link")).toHaveAttribute(
      "href",
      `/jobs/prod/runs/${EARLIER_RUN_ID}/tasks/gold.sales`,
    );
    expect(within(third).getByRole("link")).toContainElement(third.querySelector("time"));
    expect(third.querySelector("time")).toHaveAttribute("datetime", EARLIER.started_at);
    expect(within(third).getByText("›")).toHaveAttribute("aria-hidden", "true");
    expect(historyPaths(server.sent)).toEqual([`${HISTORY}?repository=analytics&limit=20`]);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("marks this run's attempts without a link to the same page", async () => {
    open(page([THIS_FAILED, EARLIER]));

    const [mine, earlier] = rows(await table()) as [HTMLElement, HTMLElement];
    expect(within(mine).queryByRole("link")).toBeNull();
    expect(within(mine).getByText("This run")).toHaveClass("row-name");
    expect(within(mine).getByText("This run").tagName).toBe("SPAN");
    expect(within(mine).queryByText("›")).toBeNull();
    expect(within(earlier).getByRole("link")).toHaveClass("row-name");
  });

  it("shows each outcome as glyph and word, and a dash for what was not measured", async () => {
    const statuses = [
      ["succeeded", "Succeeded", "pill-ok"],
      ["failed", "Failed", "pill-bad"],
      ["timed_out", "Timed out", "pill-bad"],
      ["lost", "Lost", "pill-bad"],
      ["cancelled", "Cancelled", "pill-neutral"],
      ["released", "Released", "pill-neutral"],
      ["running", "Running", "pill-accent"],
    ] as const;
    const entries = statuses.map(([status], index) =>
      aHistoryEntry({
        run_id: `${String(index)}a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f${String(index)}`,
        status,
        started_at: `2026-11-1${String(index)}T01:00:0${String(index)}Z`,
        // A running attempt has not finished; a lost one ended with no time the server knows.
        ...(status === "running" || status === "lost"
          ? { finished_at: null, duration_seconds: null }
          : {}),
      }),
    );
    const unmeasured = aHistoryEntry({
      run_id: "9f8e7d6c-5b4a-4392-8170-6f5e4d3c2b1a",
      status: "skipped‮",
      started_at: "2026-11-08T02:00:00Z",
      finished_at: null,
      duration_seconds: null,
      peak_memory_bytes: null,
      cpu_seconds: null,
      bytes_read: null,
      engine_version: null,
      lakana_version: null,
    });
    open(page([...entries, unmeasured]));

    const all = rows(await table());
    statuses.forEach(([, word, tint], index) => {
      const label = within(all[index] as HTMLElement)
        .getByText(word)
        .closest(".status-label");
      expect(label).toHaveClass("pill", tint);
      expect(label?.querySelector("svg")).not.toBeNull();
    });
    expect(cells(all[6] as HTMLElement)[3]).toBe("–Not finished yet");
    expect(cells(all[3] as HTMLElement)[3]).toBe("–Not measured");
    const last = all.at(-1) as HTMLElement;
    expect(last.querySelector(".status-label")).toHaveClass("pill-neutral");
    expect(cells(last).slice(3)).toEqual([
      "–Not measured",
      "–Not measured",
      "–Not measured",
      "–Not measured",
      "Not recorded",
      "›",
    ]);
    // A status this interface has no word for is the other state, named as the server sent it,
    // its hidden character marked.
    expect(cells(last)[2]).toMatch(/^skipped.+/u);
    expect(
      within(last).getAllByRole("cell")[2]?.querySelector(".status-glyph-other"),
    ).not.toBeNull();
    for (const cell of within(last).getAllByRole("cell").slice(3, 7)) {
      expect(cell).toHaveClass("number");
    }
  });

  it("reads the next page with Show more, the first new row taking the focus", async () => {
    const user = userEvent.setup();
    const { server } = open((request) =>
      request.path.includes("cursor=c2") ? page([OLDEST]) : page([THIS_FAILED, EARLIER], "c2"),
    );

    await table();
    await user.click(screen.getByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(rows(screen.getByRole("table"))).toHaveLength(3);
    });
    const third = rows(screen.getByRole("table"))[2] as HTMLElement;
    await waitFor(() => {
      expect(third).toHaveFocus();
    });
    expect(within(third).getByRole("link")).toHaveAttribute(
      "href",
      `/jobs/prod/runs/${OLDEST_RUN_ID}/tasks/gold.sales`,
    );
    expect(historyPaths(server.sent)).toEqual([
      `${HISTORY}?repository=analytics&limit=20`,
      `${HISTORY}?repository=analytics&limit=20&cursor=c2`,
    ]);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("puts the focus on the heading when Show more fails, with Try again", async () => {
    const user = userEvent.setup();
    let fail = true;
    const { server } = open((request) => {
      if (!request.path.includes("cursor=c2")) {
        return page([THIS_FAILED, EARLIER], "c2");
      }
      return fail
        ? { status: 503, body: { detail: "The server is restarting. Try again in a minute." } }
        : page([OLDEST]);
    });

    await table();
    await user.click(screen.getByRole("button", { name: "Show more" }));

    expect(
      await screen.findByText("The server is restarting. Try again in a minute."),
    ).toBeInTheDocument();
    const heading = screen.getByRole("heading", { level: 2, name: HEADING });
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(rows(screen.getByRole("table"))).toHaveLength(2);

    fail = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => {
      expect(rows(screen.getByRole("table"))).toHaveLength(3);
    });
    await waitFor(() => {
      expect(rows(screen.getByRole("table"))[2]).toHaveFocus();
    });
    expect(historyPaths(server.sent)).toHaveLength(3);
  });

  it("puts the focus on the heading when Show more brings no row", async () => {
    const user = userEvent.setup();
    open((request) =>
      request.path.includes("cursor=c2") ? page([]) : page([THIS_FAILED, EARLIER], "c2"),
    );

    await table();
    await user.click(screen.getByRole("button", { name: "Show more" }));

    const heading = screen.getByRole("heading", { level: 2, name: HEADING });
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(rows(screen.getByRole("table"))).toHaveLength(2);
    expect(screen.queryByText("This task has not run before.")).toBeNull();
  });

  it("shows the server's message without Try again when it refuses a later page's cursor", async () => {
    const user = userEvent.setup();
    const { server } = open((request) =>
      request.path.includes("cursor=c2")
        ? { status: 422, body: { detail: "The cursor c2 was not issued by this server." } }
        : page([THIS_FAILED, EARLIER], "c2"),
    );

    await table();
    await user.click(screen.getByRole("button", { name: "Show more" }));

    expect(
      await screen.findByText("The cursor c2 was not issued by this server."),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 2, name: HEADING })).toHaveFocus();
    });
    expect(historyPaths(server.sent)).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(rows(screen.getByRole("table"))).toHaveLength(2);
  });

  it("says when the task has not run before", async () => {
    open(page([]));

    expect(await screen.findByText("This task has not run before.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "History of gold.sales" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("says why a reader without the right cannot see the history", async () => {
    const { server } = open({
      status: 403,
      body: { detail: "You may not read the runs of prod." },
    });

    await waitFor(() => {
      expect(historyPaths(server.sent)).toHaveLength(1);
    });
    expect(
      await screen.findByText(
        "You cannot see this task's history: it is kept with the runs of the environment prod, which you may not read. Ask an administrator for read access to prod.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.queryByText("You may not read the runs of prod.")).toBeNull();
  });

  it("shows the server's message for a task the server does not know", async () => {
    const { server } = open({
      status: 404,
      body: { detail: "No job nightly_sales declares a task gold.sales in analytics." },
    });

    expect(
      await screen.findByText("No job nightly_sales declares a task gold.sales in analytics."),
    ).toBeInTheDocument();
    expect(historyPaths(server.sent)).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.queryByText("This task has not run before.")).toBeNull();
  });

  it("shows the error state with Try again when the server cannot be reached", async () => {
    const user = userEvent.setup();
    let fail = true;
    const { server } = open(() =>
      fail
        ? { status: 503, body: { detail: "The server is restarting. Try again in a minute." } }
        : page([EARLIER]),
    );

    expect(
      await screen.findByText("The server is restarting. Try again in a minute."),
    ).toHaveAttribute("role", "alert");
    expect(screen.queryByText("This task has not run before.")).toBeNull();

    fail = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(rows(await table())).toHaveLength(1);
    expect(historyPaths(server.sent)).toHaveLength(2);
  });
});
