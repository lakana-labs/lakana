import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import i18next from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { JobOut } from "../api/jobs";
import { aDelivery, aJob, type JobChanges, DELIVERY_ID } from "../test/jobs";
import { expectPending } from "../test/pending";
import { renderShell } from "../test/render";
import type { FakeAnswer, FakeRoute, FakeServer } from "../test/server";
import { TEST_READ_EVERY_MS, TEST_READS } from "./useTestDelivery";

const ENV = "/api/v1/environments/prod";
const PAGE = "/jobs/prod/job/analytics/daily_sales";
const JOB_READ = `GET ${ENV}/jobs/daily_sales`;
const TEST = `POST ${ENV}/jobs/daily_sales/notify-test`;
const READ = `GET ${ENV}/notifications/${DELIVERY_ID}`;
const DOCS = "how-to/get-told-when-a-job-fails/#what-a-delivery-can-show";

/** A job that notifies through the secret `alerts-webhook`, which the reader may test. */
const JOB_FIELDS: JobChanges = {
  name: "daily_sales",
  notify: { format: "slack", events: ["failed", "recovered"], secret: "alerts-webhook" },
  actions: ["run", "pause", "resume", "notify_test"],
};
const JOB = aJob(JOB_FIELDS);

const PENDING = aDelivery({ state: "pending", attempts: 0, delivered_at: null });

const when = (iso: string): string =>
  new Intl.DateTimeFormat(i18next.language, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );

/**
 * Opens the page of `daily_sales`, waits for its facts, and sets up a user whose waits move the
 * fake clock.
 *
 * @param job - What the server answers for the job.
 * @param routes - The test's and the delivery's routes.
 * @returns The fake server and the user.
 */
async function openJob(
  job: JobOut | (() => FakeAnswer),
  routes: Record<string, FakeRoute> = {},
): Promise<{ server: FakeServer; user: UserEvent }> {
  const { server } = renderShell(PAGE, {
    routes: {
      [JOB_READ]: typeof job === "function" ? job : { status: 200, body: job },
      [`GET ${ENV}/runs`]: { status: 200, body: [] },
      ...routes,
    },
  });
  await screen.findByText("Notifies", { selector: "dt" });
  return { server, user: userEvent.setup({ advanceTimers: vi.advanceTimersByTime }) };
}

/**
 * The answer beside Notifies.
 *
 * @returns The definition.
 */
function notifies(): HTMLElement {
  const dd = screen.getByText("Notifies", { selector: "dt" }).nextElementSibling;
  if (!(dd instanceof HTMLElement)) {
    throw new Error("no answer beside Notifies");
  }
  return dd;
}

/**
 * The status line of the test, under Send a test.
 *
 * @returns The line.
 */
function outcome(): HTMLElement {
  return within(notifies()).getByRole("status");
}

/**
 * Lets the timers run for a while, with every answer they bring.
 *
 * @param ms - How long.
 */
async function tick(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/**
 * Answers the delivery's reads in turn, the last answer again after them.
 *
 * @param answers - The answers, in order.
 * @returns The route.
 */
function inTurn(...answers: FakeRoute[]): FakeRoute {
  let next = 0;
  return (request) => {
    const route = answers[Math.min(next, answers.length - 1)] as FakeRoute;
    next += 1;
    return typeof route === "function" ? route(request) : route;
  };
}

/** The route of a test the server queued. */
const QUEUED: FakeRoute = { status: 202, body: { delivery_id: DELIVERY_ID } };

/**
 * The requests that queued a test.
 *
 * @param server - The fake server.
 * @returns The requests.
 */
const tests = (server: FakeServer): FakeServer["sent"] =>
  server.sent.filter(
    (request) => request.method === "POST" && request.path.endsWith("/notify-test"),
  );

/**
 * The requests that read the delivery.
 *
 * @param server - The fake server.
 * @returns How many there were.
 */
const reads = (server: FakeServer): number =>
  server.sent.filter((request) => request.path.startsWith(`${ENV}/notifications/`)).length;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("SendTest", () => {
  it("offers Send a test only to whom the server lists it, for a job that notifies", async () => {
    await openJob(JOB);
    expect(within(notifies()).getByRole("button", { name: "Send a test" })).not.toHaveClass(
      "button-primary",
    );
    cleanup();

    await openJob({ ...JOB, actions: ["run", "pause", "resume"] });
    expect(notifies()).toHaveTextContent("via secret alerts-webhook");
    expect(screen.queryByRole("button", { name: "Send a test" })).toBeNull();
    cleanup();

    await openJob({ ...JOB, notify: null });
    expect(notifies()).toHaveTextContent("No notification.");
    expect(screen.queryByRole("button", { name: "Send a test" })).toBeNull();
  });

  it("says Sending… and then that the message was delivered, the focus staying on the button", async () => {
    const delivered = aDelivery({ state: "delivered", attempts: 1 });
    const { server, user } = await openJob(JOB, {
      [TEST]: QUEUED,
      [READ]: inTurn({ status: 200, body: PENDING }, { status: 200, body: delivered }),
    });
    const button = within(notifies()).getByRole("button", { name: "Send a test" });

    await user.click(button);

    await waitFor(() => {
      expect(reads(server)).toBe(1);
    });
    expectPending(button);
    expect(outcome()).toHaveTextContent("Sending a test message…");
    expect(button).toHaveFocus();
    await tick(TEST_READ_EVERY_MS);

    expect(outcome()).toHaveTextContent(
      `Delivered The test message reached the webhook at ${when(delivered.delivered_at as string)}.`,
    );
    expect(within(outcome()).getByText("Delivered").closest(".pill")).toHaveClass("pill-ok");
    expect(button).not.toHaveAttribute("aria-disabled");
    expect(button).toHaveFocus();
    expect(tests(server)).toEqual([expect.objectContaining({ body: { repository: "analytics" } })]);
  });

  it("leaves the time out of a delivered test whose delivery time the server did not send", async () => {
    const delivered = aDelivery({ state: "delivered", attempts: 1, delivered_at: null });
    const { user } = await openJob(JOB, {
      [TEST]: QUEUED,
      [READ]: { status: 200, body: delivered },
    });

    await user.click(within(notifies()).getByRole("button", { name: "Send a test" }));

    await waitFor(() => {
      expect(outcome()).toHaveTextContent("Delivered The test message reached the webhook.");
    });
    expect(outcome()).not.toHaveTextContent(when(delivered.created_at));
  });

  it("says why a delivery failed and what to do, marking the server's text", async () => {
    const failed = aDelivery({
      state: "failed",
      attempts: 1,
      delivered_at: null,
      last_result:
        "secret `alerts​-webhook` does not exist in this environment (create it with lakana secret create)",
    });
    const { user } = await openJob(JOB, { [TEST]: QUEUED, [READ]: { status: 200, body: failed } });

    await user.click(within(notifies()).getByRole("button", { name: "Send a test" }));

    await waitFor(() => {
      expect(outcome()).toHaveTextContent("Failed");
    });
    expect(within(outcome()).getByText("Failed").closest(".pill")).toHaveClass("pill-bad");
    const reason = within(outcome()).getByText("Last answer:", { exact: false });
    expect(reason).toHaveClass("jobs-delivery-reason");
    expect(reason).toHaveTextContent(
      "Last answer: secret `alertsU+200B-webhook` does not exist in this environment (create it with lakana secret create)",
    );
    expect(within(reason).getByText("U+200B")).toHaveClass("char-mark");
    expect(outcome()).toHaveTextContent(
      "Check the secret alerts-webhook and the address it holds, then send a test again.",
    );
    const link = within(outcome()).getByRole("link", { name: /What this means/ });
    expect(link.getAttribute("href")).toMatch(new RegExp(`${DOCS}$`));
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).toHaveTextContent("(opens in a new tab)");
    expect(screen.queryByRole("button", { name: "Look again" })).toBeNull();
  });

  it("says Failed and what to do when the delivery has no reason", async () => {
    const failed = aDelivery({
      state: "failed",
      attempts: 0,
      delivered_at: null,
      last_result: null,
    });
    const { user } = await openJob(JOB, { [TEST]: QUEUED, [READ]: { status: 200, body: failed } });

    await user.click(within(notifies()).getByRole("button", { name: "Send a test" }));

    await waitFor(() => {
      expect(outcome()).toHaveTextContent(
        "Failed Check the secret alerts-webhook and the address it holds, then send a test again. What this means",
      );
    });
    expect(outcome()).not.toHaveTextContent("Last answer");
  });

  it("names the job's secret in words when the server did not send its name", async () => {
    const failed = aDelivery({
      state: "failed",
      attempts: 2,
      delivered_at: null,
      last_result: null,
    });
    const job = { ...JOB, notify: { format: "json", events: ["failed"] } } as const;
    const { user } = await openJob(job, { [TEST]: QUEUED, [READ]: { status: 200, body: failed } });

    await user.click(within(notifies()).getByRole("button", { name: "Send a test" }));

    await waitFor(() => {
      expect(outcome()).toHaveTextContent(
        "Check the secret that holds the job's webhook address, then send a test again.",
      );
    });
  });

  it("says the test is still queued after the wait, with Look again", async () => {
    const { server, user } = await openJob(JOB, {
      [TEST]: QUEUED,
      [READ]: { status: 200, body: PENDING },
    });
    const button = within(notifies()).getByRole("button", { name: "Send a test" });
    await user.click(button);
    await waitFor(() => {
      expect(reads(server)).toBe(1);
    });

    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));

    expect(reads(server)).toBe(TEST_READS);
    expect(outcome()).toHaveTextContent(
      "Queued Still queued: no worker has taken it yet. Is a worker running?",
    );
    expect(outcome()).not.toHaveTextContent("Delivered");
    expect(outcome().querySelector(".pending-sign")).toBeNull();
    expect(button.querySelector(".pending-sign")).toBeNull();
    expect(within(outcome()).queryByRole("button")).toBeNull();
    const again = within(notifies()).getByRole("button", { name: "Look again" });

    await user.click(again);

    expect(button).toHaveFocus();
    expect(outcome()).toHaveTextContent("Sending a test message…");
    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));
    expect(reads(server)).toBe(2 * TEST_READS);
    expect(tests(server)).toHaveLength(1);
    expect(within(notifies()).getByRole("button", { name: "Look again" })).toBeInTheDocument();
  });

  it("says the test is still being tried, with the attempt, after the wait", async () => {
    const trying = aDelivery({
      state: "pending",
      attempts: 2,
      max_attempts: 5,
      delivered_at: null,
      next_attempt_at: "2026-11-18T09:16:31Z",
      last_result: "the server answered 503",
    });
    const { server, user } = await openJob(JOB, {
      [TEST]: QUEUED,
      [READ]: { status: 200, body: trying },
    });
    await user.click(within(notifies()).getByRole("button", { name: "Send a test" }));
    await waitFor(() => {
      expect(reads(server)).toBe(1);
    });

    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));

    expect(outcome()).toHaveTextContent(
      "Retrying Still trying: attempt 2 of 5. Last answer: the server answered 503",
    );
    expect(within(outcome()).getByText("Last answer:", { exact: false })).toHaveClass(
      "jobs-delivery-reason",
    );
    expect(within(outcome()).getByText("Retrying").closest(".pill")).toHaveClass("pill-accent");
    expect(within(outcome()).queryByRole("button")).toBeNull();
    expect(within(notifies()).getByRole("button", { name: "Look again" })).toBeInTheDocument();
  });

  it("says Sending for a first attempt still without an answer after the wait", async () => {
    const sending = aDelivery({
      state: "pending",
      attempts: 1,
      max_attempts: 5,
      delivered_at: null,
      next_attempt_at: null,
      last_result: null,
    });
    const { server, user } = await openJob(JOB, {
      [TEST]: QUEUED,
      [READ]: { status: 200, body: sending },
    });
    await user.click(within(notifies()).getByRole("button", { name: "Send a test" }));
    await waitFor(() => {
      expect(reads(server)).toBe(1);
    });

    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));

    expect(outcome()).toHaveTextContent("Sending Still trying: attempt 1 of 5.");
    expect(outcome()).not.toHaveTextContent("Retrying");
    expect(outcome()).not.toHaveTextContent("Last answer");
    expect(within(notifies()).getByRole("button", { name: "Look again" })).toBeInTheDocument();
  });

  it("shows the server's refusal when the job has no usable notify any more", async () => {
    const { server, user } = await openJob(JOB, {
      [TEST]: {
        status: 409,
        body: { code: "conflict", detail: "Job daily_sales has no usable notify: in ‮prod." },
      },
    });
    const button = within(notifies()).getByRole("button", { name: "Send a test" });

    await user.click(button);

    await waitFor(() => {
      expect(within(notifies()).getByRole("alert")).toHaveTextContent(
        "Job daily_sales has no usable notify: in U+202Eprod.",
      );
    });
    expect(outcome()).toBeEmptyDOMElement();
    expect(tests(server)).toHaveLength(1);
    await tick(10_000);
    expect(reads(server)).toBe(0);
    expect(screen.queryByRole("button", { name: "Look again" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(button).toHaveFocus();
  });

  it("shows the error state with Try again when the server cannot be reached", async () => {
    const { server, user } = await openJob(JOB, {
      [TEST]: QUEUED,
      [READ]: {
        status: 503,
        body: { code: "service_unavailable", detail: "The server is busy; try again." },
      },
    });
    const button = within(notifies()).getByRole("button", { name: "Send a test" });
    await user.click(button);
    await waitFor(() => {
      expect(reads(server)).toBe(1);
    });

    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));

    expect(reads(server)).toBe(TEST_READS);
    expect(within(notifies()).getByRole("alert")).toHaveTextContent(
      "The server is busy; try again.",
    );
    server.route({ [READ]: { status: 200, body: aDelivery({ state: "delivered", attempts: 1 }) } });

    await user.click(within(notifies()).getByRole("button", { name: "Try again" }));

    expect(button).toHaveFocus();
    await waitFor(() => {
      expect(outcome()).toHaveTextContent("Delivered");
    });
    expect(reads(server)).toBe(TEST_READS + 1);
    expect(within(notifies()).queryByRole("alert")).toBeNull();
  });

  it("shows only the problem when the test could not be sent, Send a test being the retry", async () => {
    const { server, user } = await openJob(JOB, {
      [TEST]: {
        status: 503,
        body: { code: "service_unavailable", detail: "The server is busy; try again." },
      },
    });
    const button = within(notifies()).getByRole("button", { name: "Send a test" });

    await user.click(button);

    await waitFor(() => {
      expect(within(notifies()).getByRole("alert")).toHaveTextContent(
        "The server is busy; try again.",
      );
    });
    expect(tests(server)).toHaveLength(1);
    expect(outcome()).toBeEmptyDOMElement();
    expect(within(notifies()).queryByRole("button", { name: "Try again" })).toBeNull();
    expect(within(notifies()).queryByRole("button", { name: "Look again" })).toBeNull();
    await tick(10_000);
    expect(tests(server)).toHaveLength(1);
    expect(reads(server)).toBe(0);
    expect(button).toHaveFocus();
    server.route({ [TEST]: QUEUED, [READ]: { status: 200, body: aDelivery() } });

    await user.click(button);

    await waitFor(() => {
      expect(outcome()).toHaveTextContent("Delivered");
    });
    expect(tests(server)).toHaveLength(2);
    expect(within(notifies()).queryByRole("alert")).toBeNull();
  });

  it("keeps the wait and its outcome while the job is read again", async () => {
    let jobReads = 0;
    const { server, user } = await openJob(
      () => {
        jobReads += 1;
        return {
          status: 200,
          body: aJob({ ...JOB_FIELDS, next_run_at: `2026-11-${String(17 + jobReads)}T01:00:00Z` }),
        };
      },
      {
        [TEST]: QUEUED,
        [READ]: { status: 200, body: PENDING },
      },
    );
    await tick(15_000);
    const button = within(notifies()).getByRole("button", { name: "Send a test" });
    await user.click(button);
    await waitFor(() => {
      expect(reads(server)).toBe(1);
    });

    await tick(14_000);
    expect(jobReads).toBe(1);
    await tick(1_000);

    await waitFor(() => {
      expect(jobReads).toBe(2);
    });
    await waitFor(() => {
      expect(screen.getByText("Schedule", { selector: "dt" }).nextElementSibling).toHaveTextContent(
        when("2026-11-19T01:00:00Z"),
      );
    });
    expect(notifies()).toContainElement(button);
    expect(outcome()).toHaveTextContent("Sending a test message…");
    expectPending(button);
    server.route({ [READ]: { status: 200, body: aDelivery({ state: "delivered", attempts: 1 }) } });
    await tick(TEST_READ_EVERY_MS);

    expect(outcome()).toHaveTextContent("Delivered");
    expect(tests(server)).toHaveLength(1);
  });
});
