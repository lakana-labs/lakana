import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import {
  aDriftResult,
  aVersion,
  MODEL_API,
  modelRoutes,
  NEWEST_RUN,
  pageOf,
  TRAINED,
} from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";

/** A request the fake server saw. */
type SentRequest = ReturnType<typeof fakeServer>["sent"][number];
import { AreaScreen } from "./ModelsScreen";

const DRIFT = "/models/prod/gold/churn_model/versions/7/drift";
const DRIFT_API = `${MODEL_API}/drift`;

/** The newest run's results: one steady feature, one fired, and a forecast's segment. */
const NEWEST = [
  aDriftResult(),
  aDriftResult({
    id: "e2",
    column: "plan",
    state: "fired",
    measure: "psi",
    observed: {
      measure: "psi",
      psi: 0.31,
      null_rate: 0,
      rows: 48_000,
      nulls: 0,
      top: "yearly",
      share: 0.52,
    },
    band: { threshold: 0.2, null_rate: 0, null_rate_shift: 0.1, top: "monthly", share: 0.7 },
    alert:
      "gold.churn_model version 7: feature plan drifted (PSI 0.31 against 0.20); its most common value is yearly at 52.0 %, usually monthly at 70.0 %. Check the scoring set customers.",
  }),
  aDriftResult({
    id: "e3",
    kind: "prediction",
    column: "churn_probability",
    segment: { horizon: 3 },
    scoring_set: null,
    observed: { measure: "psi", psi: 0.02, null_rate: 0, rows: 4_000, nulls: 0, median: 0.12 },
    band: {
      threshold: 0.2,
      null_rate: 0,
      null_rate_shift: 0.1,
      median: 0.11,
      reference: "first_run",
    },
  }),
];

/**
 * Renders a version's Drift tab.
 *
 * @param routes - Routes that differ.
 * @returns The fake server and a user-event session.
 */
function renderDrift(routes: Record<string, FakeRoute> = {}) {
  const server = fakeServer(
    modelRoutes({
      [`GET ${DRIFT_API}`]: (request: SentRequest) =>
        request.path.includes("column=")
          ? pageOf(
              [
                aDriftResult(),
                aDriftResult({ id: "h2", observed_at: "2026-12-10T05:00:00Z", run_id: "8b7a6d5c" }),
              ],
              "h2",
            )
          : pageOf(NEWEST),
      ...routes,
    }),
  );
  const router = createMemoryRouter([{ path: "/models/*", element: <AreaScreen /> }], {
    initialEntries: [DRIFT],
  });
  render(<RouterProvider router={router} />);
  return { server, user: userEvent.setup() };
}

/**
 * The paths of the drift reads sent so far.
 *
 * @param server - The fake server.
 * @param server.sent - Its requests.
 * @returns The paths.
 */
function driftReads(server: { readonly sent: readonly SentRequest[] }): string[] {
  return server.sent.map((request) => request.path).filter((path) => path.startsWith(DRIFT_API));
}

/**
 * The newest run's results, once they are read.
 *
 * @returns The list's region.
 */
async function newestResults(): Promise<HTMLElement> {
  await screen.findByRole("heading", { name: "3 results of the newest run" });
  return screen.getByRole("region", { name: "Results of the newest run" });
}

describe("a version's drift", () => {
  it("shows the newest run's results with the new and the usual value", async () => {
    const { server } = renderDrift();

    const summary = await screen.findByRole("region", { name: "Drift" });
    expect(within(summary).getByText("Needs a look")).toBeInTheDocument();
    expect(within(summary).getByText("1 column needs a look")).toBeInTheDocument();
    expect(within(summary).getByRole("link", { name: "Run 9c8b7a6d" })).toBeInTheDocument();
    const results = await newestResults();
    const steady = within(results).getByRole("row", { name: /tenure_months/ });
    expect(within(steady).getByText("Feature")).toBeInTheDocument();
    expect(within(steady).getByText("Steady")).toBeInTheDocument();
    expect(within(steady).getByText("PSI")).toBeInTheDocument();
    expect(within(steady).getByText("PSI 0.04, median 24")).toBeInTheDocument();
    expect(within(steady).getByText("alerts from PSI 0.20, median 23")).toBeInTheDocument();
    expect(within(steady).getByText("against the training data")).toBeInTheDocument();
    expect(driftReads(server)).toEqual([`${DRIFT_API}?limit=100&version=7&run_id=${NEWEST_RUN}`]);
  });

  it("shows a fired result's alert", async () => {
    renderDrift();

    const results = await newestResults();
    expect(
      within(results).getByText(/feature plan drifted \(PSI 0\.31 against 0\.20\)/),
    ).toBeInTheDocument();
    const fired = within(results).getByRole("row", { name: /^plan/ });
    expect(within(fired).getByText("Needs a look")).toBeInTheDocument();
    expect(within(fired).getByText("PSI 0.31, most common yearly (52.0 %)")).toBeInTheDocument();
  });

  it("shows segments of a forecast's prediction drift", async () => {
    renderDrift();

    const results = await newestResults();
    const forecast = within(results).getByRole("row", { name: /churn_probability/ });
    expect(within(forecast).getByText("Prediction")).toBeInTheDocument();
    expect(within(forecast).getByText("horizon 3")).toBeInTheDocument();
    expect(within(forecast).getByText("against the first run")).toBeInTheDocument();
  });

  it("filters by kind and state", async () => {
    const { server, user } = renderDrift();
    await newestResults();

    await user.click(screen.getByRole("button", { name: /Kind/ }));
    await user.click(await screen.findByRole("option", { name: "Prediction" }));
    await user.click(screen.getByRole("button", { name: /State/ }));
    await user.click(await screen.findByRole("option", { name: "Needs a look" }));

    expect(driftReads(server)).toEqual([
      `${DRIFT_API}?limit=100&version=7&run_id=${NEWEST_RUN}`,
      `${DRIFT_API}?limit=100&version=7&kind=prediction&run_id=${NEWEST_RUN}`,
      `${DRIFT_API}?limit=100&version=7&kind=prediction&state=fired&run_id=${NEWEST_RUN}`,
    ]);
  });

  it("says when no result of the newest run matches the filters", async () => {
    const { user } = renderDrift({
      [`GET ${DRIFT_API}`]: (request: SentRequest) =>
        request.path.includes("state=") ? pageOf([]) : pageOf(NEWEST),
    });
    await newestResults();

    await user.click(screen.getByRole("button", { name: /State/ }));
    await user.click(
      await screen.findByRole("option", { name: "Not judged: no figures recorded" }),
    );

    expect(
      await screen.findByText("No result of the newest run matches these filters."),
    ).toBeInTheDocument();
  });

  it("lists a column's history of 30 days", async () => {
    const { server, user } = renderDrift();
    const results = await newestResults();

    const open = within(results).getByRole("button", { name: "History of tenure_months" });
    expect(open).toHaveAttribute("aria-expanded", "false");
    await user.click(open);

    expect(open).toHaveAttribute("aria-expanded", "true");
    const history = await screen.findByRole("table", { name: "History of tenure_months" });
    expect(within(history).getAllByRole("row")).toHaveLength(3);
    expect(within(history).getByRole("link", { name: "Run 8b7a6d5c" })).toBeInTheDocument();
    expect(driftReads(server)).toContain(
      `${DRIFT_API}?limit=100&version=7&column=tenure_months&days=30`,
    );
    await user.click(
      within(history.parentElement as HTMLElement).getByRole("button", { name: "Show more" }),
    );
    expect(driftReads(server)).toContain(
      `${DRIFT_API}?limit=100&version=7&column=tenure_months&days=30&cursor=h2`,
    );
    await user.click(open);
    expect(screen.queryByRole("table", { name: "History of tenure_months" })).toBeNull();
  });

  it("says the version was never scored", async () => {
    const { server } = renderDrift({
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, { ...TRAINED, drift: null }),
      },
    });

    expect(
      await screen.findByText(
        "This version was never scored with drift on. A scoring run with drift on judges each feature against the training data.",
      ),
    ).toBeInTheDocument();
    expect(driftReads(server)).toEqual([]);
  });

  it("shows a result without figures as not known, and a reason in words", async () => {
    renderDrift({
      [`GET ${DRIFT_API}`]: pageOf([
        aDriftResult({ observed: null, band: null, measure: null }),
        aDriftResult({
          id: "e2",
          column: "plan",
          state: "no_metrics",
          segment: { region: "north" },
          observed: { reason: "not_read" },
        }),
      ]),
    });

    await screen.findByRole("heading", { name: "2 results of the newest run" });
    const results = screen.getByRole("region", { name: "Results of the newest run" });
    const bare = within(results).getByRole("row", { name: /tenure_months/ });
    // The segment, the measure, the new and the usual value.
    expect(within(bare).getAllByText("Not known")).toHaveLength(4);
    const unread = within(results).getByRole("row", { name: /^plan/ });
    expect(within(unread).getByText("region north")).toBeInTheDocument();
    expect(
      within(unread).getByText("The scoring task did not read this scoring set"),
    ).toBeInTheDocument();
  });

  it("says when a column has no history in the last 30 days", async () => {
    const { user } = renderDrift({
      [`GET ${DRIFT_API}`]: (request: SentRequest) =>
        request.path.includes("column=") ? pageOf([]) : pageOf(NEWEST),
    });
    const results = await newestResults();

    await user.click(within(results).getByRole("button", { name: "History of tenure_months" }));

    expect(
      await screen.findByText("No result for this column in the last 30 days."),
    ).toBeInTheDocument();
  });

  it("says when a column's history, or its next page, could not be read", async () => {
    const { user } = renderDrift({
      [`GET ${DRIFT_API}`]: (request: SentRequest) => {
        if (request.path.includes("column=plan")) {
          return { status: 500, body: { detail: "Down." } };
        }
        if (request.path.includes("cursor=")) {
          return { status: 500, body: { detail: "Down." } };
        }
        return request.path.includes("column=") ? pageOf([aDriftResult()], "h2") : pageOf(NEWEST);
      },
    });
    const results = await newestResults();

    await user.click(within(results).getByRole("button", { name: "History of plan" }));
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();

    await user.click(within(results).getByRole("button", { name: "History of tenure_months" }));
    const history = await screen.findByRole("table", { name: "History of tenure_months" });
    await user.click(
      within(history.parentElement as HTMLElement).getByRole("button", { name: "Show more" }),
    );
    expect(
      await within(history.parentElement as HTMLElement).findByRole("alert"),
    ).toBeInTheDocument();
  });

  it("says when the newest run is not named", async () => {
    const { server } = renderDrift({
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, {
          ...TRAINED,
          drift: { ...(TRAINED.drift as NonNullable<typeof TRAINED.drift>), run_id: null },
        }),
      },
    });

    expect(
      await screen.findByText("The newest run is not named, so its results cannot be listed."),
    ).toBeInTheDocument();
    expect(driftReads(server)).toEqual([]);
  });

  it("reads back as far as the newest run, past the server's 30 days", async () => {
    const day = 24 * 60 * 60 * 1000;
    const checked = new Date(Date.now() - 45.5 * day).toISOString();
    const { server } = renderDrift({
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, {
          ...TRAINED,
          drift: {
            ...(TRAINED.drift as NonNullable<typeof TRAINED.drift>),
            checked_at: checked,
          },
        }),
      },
      // As the server reads: the last `days` days, 30 when none is named.
      [`GET ${DRIFT_API}`]: (request: SentRequest) => {
        const days = Number(new URL(request.path, "http://x").searchParams.get("days") ?? 30);
        const since = Date.now() - days * day;
        return pageOf(
          [aDriftResult({ observed_at: checked })].filter(
            (each) => Date.parse(each.observed_at) >= since,
          ),
        );
      },
    });

    expect(
      await screen.findByRole("heading", { name: "1 result of the newest run" }),
    ).toBeInTheDocument();
    expect(driftReads(server)).toEqual([
      `${DRIFT_API}?limit=100&version=7&run_id=${NEWEST_RUN}&days=47`,
    ]);
  });

  it("reads a day less when the server keeps no more than that", async () => {
    const day = 24 * 60 * 60 * 1000;
    const checked = new Date(Date.now() - 89.5 * day).toISOString();
    const { server } = renderDrift({
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, {
          ...TRAINED,
          drift: {
            ...(TRAINED.drift as NonNullable<typeof TRAINED.drift>),
            checked_at: checked,
          },
        }),
      },
      // The server keeps 90 days.
      [`GET ${DRIFT_API}`]: (request: SentRequest) =>
        request.path.includes("days=91")
          ? {
              status: 422,
              body: {
                type: "ValidationError",
                detail: "days must be between 1 and 90 (got 91).",
                code: "drift_days_out_of_range",
              },
            }
          : pageOf([aDriftResult({ observed_at: checked })]),
    });

    expect(
      await screen.findByRole("heading", { name: "1 result of the newest run" }),
    ).toBeInTheDocument();
    expect(driftReads(server)).toEqual([
      `${DRIFT_API}?limit=100&version=7&run_id=${NEWEST_RUN}&days=91`,
      `${DRIFT_API}?limit=100&version=7&run_id=${NEWEST_RUN}&days=90`,
    ]);
  });

  it("says when the newest run's results could not be read", async () => {
    renderDrift({ [`GET ${DRIFT_API}`]: { status: 500, body: { detail: "Down." } } });

    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
