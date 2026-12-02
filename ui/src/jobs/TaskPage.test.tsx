import { act, screen, waitFor, within } from "@testing-library/react";
import i18next from "i18next";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  aFailure,
  aHistoryEntry,
  aJobRun,
  anAttempt,
  aTask,
  aTaskLog,
  JOB_RUN_ID,
} from "../test/jobs";
import { held } from "../test/pending";
import { type RenderedShell, renderShell, type ShellOptions } from "../test/render";

const RUN = `/api/v1/environments/prod/runs/${JOB_RUN_ID}`;
const LOG = `${RUN}/tasks/gold.sales/log`;
const PAGE = `/jobs/prod/runs/${JOB_RUN_ID}/tasks/gold.sales`;
const HISTORY = "/api/v1/environments/prod/jobs/nightly_sales/tasks/gold.sales/attempts";

const when = (iso: string): string =>
  new Intl.DateTimeFormat(i18next.language, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );

const FAILED = aTask({
  asset: "gold.sales",
  status: "failed",
  attempt: 2,
  max_attempts: 2,
  failure: aFailure("build_failed"),
});

/**
 * The hrefs of the breadcrumb's links.
 *
 * @returns The hrefs, in order.
 */
function trail(): (string | null)[] {
  return within(screen.getByRole("navigation", { name: "Breadcrumb" }))
    .getAllByRole("link")
    .map((link) => link.getAttribute("href"));
}

/**
 * Opens the task page of `gold.sales`, the task's history empty unless the routes say otherwise,
 * so that a test about something else does not see the history's answer.
 *
 * @param options - The routes of the run and the log, and any other.
 * @returns The rendered shell and the fake server.
 */
function openTask(options: ShellOptions): RenderedShell {
  return renderShell(PAGE, {
    ...options,
    routes: {
      [`GET ${HISTORY}`]: { status: 200, body: { attempts: [], next_cursor: null } },
      ...options.routes,
    },
  });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("TaskPage", () => {
  it("reads the log of an ended run once more and stops when the server cannot finish it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const run = aJobRun({ status: "failed", tasks: [FAILED] });
    const { server } = openTask({
      routes: {
        [`GET ${RUN}`]: { status: 200, body: run },
        // The server answers 200, not complete and empty, when its storage failed.
        [`GET ${LOG}`]: { status: 200, body: aTaskLog({ text: "", complete: false }) },
      },
    });
    const reads = (): number =>
      server.sent.filter((request) => request.path.endsWith("/log")).length;

    expect(
      await screen.findByText("The run has ended. This is all of the log that could be read."),
    ).toBeInTheDocument();
    const settled = reads();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(reads()).toBe(settled);
    expect(screen.queryByText("Following the log…")).toBeNull();
  });

  it("leaves out the attempt of a task that has not started", async () => {
    const waiting = aTask({
      asset: "gold.sales",
      status: "pending",
      attempt: 0,
      started_at: null,
      finished_at: null,
    });
    openTask({
      routes: {
        [`GET ${RUN}`]: { status: 200, body: aJobRun({ tasks: [waiting] }) },
        [`GET ${LOG}`]: { status: 200, body: aTaskLog() },
      },
    });

    expect(await screen.findByText("Queued")).toBeInTheDocument();
    expect(screen.queryByText("Attempt")).toBeNull();
  });

  it("has the breadcrumb through the job and the run", async () => {
    const run = aJobRun({ status: "failed", tasks: [FAILED] });
    openTask({
      routes: {
        [`GET ${RUN}`]: { status: 200, body: run },
        [`GET ${LOG}`]: {
          status: 200,
          body: aTaskLog({ text: "building gold.sales\n", attempts: [anAttempt()] }),
        },
      },
    });

    expect(
      await screen.findByRole("heading", { level: 1, name: "gold.sales" }),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(trail()).toEqual([
        "/jobs",
        "/jobs?environment=prod",
        "/jobs/prod/job/analytics/nightly_sales",
        `/jobs/prod/runs/${JOB_RUN_ID}`,
      ]);
    });
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(
      within(crumbs).getByRole("link", { name: `Run of ${when(run.created_at)}` }),
    ).toBeInTheDocument();

    expect(await screen.findByText(/The task failed with build_failed\./u)).toBeInTheDocument();
    expect(screen.getByText("2 of 2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show source" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open table" })).toHaveAttribute(
      "href",
      "/catalog/prod/gold/sales",
    );
    expect(screen.queryByRole("link", { name: "Log" })).toBeNull();
    expect(
      await screen.findByRole("region", { name: "Attempts of gold.sales" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Log of gold.sales" })).toHaveTextContent(
      "building gold.sales",
    );
    expect(document.querySelectorAll(".button-primary")).toHaveLength(0);
  });

  it("leaves the job out of the breadcrumb of a run of no job", async () => {
    const waiting = aTask({
      asset: "gold.sales",
      status: "pending",
      started_at: null,
      finished_at: null,
      waiting_for: { code: "upstream", message: "Waits for \u202Esilver.orders." },
    });
    const run = aJobRun({ job: null, trigger: null, status: "failed", tasks: [waiting] });
    openTask({
      routes: {
        [`GET ${RUN}`]: { status: 200, body: run },
        [`GET ${LOG}`]: { status: 200, body: aTaskLog() },
      },
    });

    const name = `Run of ${when(run.created_at)} (analytics)`;
    expect(await screen.findByRole("link", { name })).toHaveAttribute(
      "href",
      `/jobs/prod/runs/${JOB_RUN_ID}`,
    );
    expect(trail()).toEqual(["/jobs", "/jobs?environment=prod", `/jobs/prod/runs/${JOB_RUN_ID}`]);
    expect(await screen.findByText("Queued")).toBeInTheDocument();
    expect(screen.getByText("Waits").nextElementSibling).toHaveTextContent(
      "Waits for U+202Esilver.orders.",
    );
  });

  it("shows the history of the task between its attempts and its log", async () => {
    openTask({
      routes: {
        [`GET ${RUN}`]: { status: 200, body: aJobRun({ tasks: [FAILED] }) },
        [`GET ${LOG}`]: { status: 200, body: aTaskLog({ attempts: [anAttempt()] }) },
        [`GET ${HISTORY}`]: {
          status: 200,
          body: { attempts: [aHistoryEntry()], next_cursor: null },
        },
      },
    });

    expect(
      await screen.findByRole("region", { name: "History of gold.sales" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent),
    ).toEqual(["Facts", "Attempts", "History of this task", "Log"]);
    const heading = screen.getByRole("heading", { level: 2, name: "History of this task" });
    expect(heading).toHaveAttribute("tabindex", "-1");
    expect(heading.closest("section")).toContainElement(
      screen.getByRole("region", { name: "History of gold.sales" }),
    );
  });

  it("asks nothing about history for a task of a run of no job", async () => {
    const run = aJobRun({ job: null, trigger: null, tasks: [FAILED] });
    const { server } = openTask({
      routes: {
        [`GET ${RUN}`]: { status: 200, body: run },
        [`GET ${LOG}`]: { status: 200, body: aTaskLog() },
      },
    });

    expect(
      await screen.findByText(
        "This run belongs to no job, so this task has no history across runs.",
      ),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(server.sent.some((request) => request.path.startsWith(RUN))).toBe(true);
    });
    expect(screen.getByRole("heading", { level: 2, name: "History of this task" })).toBeVisible();
    expect(server.sent.filter((request) => request.path.includes("/attempts"))).toEqual([]);
  });

  it("an unknown task is not found with the servers sentence", async () => {
    openTask({
      routes: {
        [`GET ${RUN}`]: { status: 200, body: aJobRun() },
        [`GET ${LOG}`]: {
          status: 404,
          body: { type: "NotFoundError", detail: "No task gold.‮sales in this run." },
        },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No task gold.U+202Esales in this run.",
    );
    expect(screen.getByRole("heading", { level: 1, name: "gold.sales" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to Jobs" })).toHaveAttribute("href", "/jobs");
    expect(screen.queryByRole("region", { name: "Log of gold.sales" })).toBeNull();
  });

  it("an unknown run says so once, with the servers sentence", async () => {
    openTask({
      routes: {
        [`GET ${RUN}`]: {
          status: 404,
          body: { type: "NotFoundError", detail: `No run ${JOB_RUN_ID} in prod.` },
        },
        [`GET ${LOG}`]: {
          status: 404,
          body: { type: "NotFoundError", detail: `No run ${JOB_RUN_ID} in prod.` },
        },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(`No run ${JOB_RUN_ID} in prod.`);
    await waitFor(() => {
      expect(screen.getAllByRole("alert")).toHaveLength(1);
    });
    expect(screen.getByRole("link", { name: "Run" })).toHaveAttribute(
      "href",
      `/jobs/prod/runs/${JOB_RUN_ID}`,
    );
  });

  it("says it is loading the task after a second", async () => {
    const answer = held();
    openTask({
      routes: { [`GET ${RUN}`]: answer.route, [`GET ${LOG}`]: { status: 200, body: aTaskLog() } },
    });

    expect(await screen.findByText("Loading the task…")).toHaveAttribute("role", "status");
    answer.release({ status: 200, body: aJobRun({ tasks: [aTask({ asset: "gold.sales" })] }) });
    await waitFor(() => {
      expect(screen.queryByText("Loading the task…")).toBeNull();
    });
  });

  it("a run that cannot be read says so with Try again and still follows the log", async () => {
    openTask({
      routes: {
        [`GET ${RUN}`]: {
          status: 500,
          body: { type: "InternalError", detail: "The database is down." },
        },
        [`GET ${LOG}`]: { status: 200, body: aTaskLog() },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.queryByText("Loading the task…")).toBeNull();
    expect(await screen.findByRole("region", { name: "Log of gold.sales" })).toBeInTheDocument();
  });
});
