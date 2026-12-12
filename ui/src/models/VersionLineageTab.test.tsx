import { render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import {
  aDriftResult,
  aVersion,
  EARLIER_RUN,
  MODEL_API,
  modelRoutes,
  pageOf,
} from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";
import { assetNode, graphEdge, graphNode, LINEAGE_PATH } from "../test/table";
import { AreaScreen } from "./ModelsScreen";

const LINEAGE = "/models/prod/gold/churn_model/versions/7/lineage";

/** The model's node, as the lineage answers it. */
const MODEL = graphNode("table", "gold.churn_model", 0, { table_type: "artifact" });

/** The scoring asset that reads the model and writes `gold.churn_scores`. */
const SCORER = assetNode("gold.churn_scores", 1);

/** What the model feeds, as the declared lineage answers it. */
const FEEDS = {
  status: 200,
  body: {
    nodes: [MODEL, SCORER, graphNode("table", "gold.churn_scores", 1)],
    edges: [
      graphEdge("reads", SCORER, MODEL),
      graphEdge("builds", SCORER, graphNode("table", "gold.churn_scores", 1)),
    ],
    next_cursor: null,
  },
};

/**
 * Renders a version's Lineage tab.
 *
 * @param routes - Routes that differ.
 * @returns The fake server.
 */
function renderLineage(routes: Record<string, FakeRoute> = {}) {
  const server = fakeServer(
    modelRoutes({
      [`GET ${MODEL_API}/drift`]: pageOf([
        aDriftResult(),
        aDriftResult({ column: "plan", state: "fired", alert: "plan moved." }),
        aDriftResult({
          run_id: EARLIER_RUN,
          observed_at: "2026-12-10T05:00:00Z",
          table: null,
          pointer: null,
        }),
      ]),
      [`GET ${LINEAGE_PATH}`]: FEEDS,
      ...routes,
    }),
  );
  const router = createMemoryRouter([{ path: "/models/*", element: <AreaScreen /> }], {
    initialEntries: [LINEAGE],
  });
  render(<RouterProvider router={router} />);
  return { server };
}

describe("a version's lineage", () => {
  it("names the tables the version was trained on, with the snapshot each read", async () => {
    renderLineage();

    const trained = await screen.findByRole("table", { name: "Trained on" });
    const rows = within(trained)
      .getAllByRole("row")
      .slice(1)
      .map((row) => row.textContent);
    expect(rows).toEqual([
      "gold.churn_labelsSpine of train4589123456789012345",
      "gold.customer_featuresFeature table of train4589123456789012346",
      "gold.plansInput plansNo snapshot",
    ]);
    expect(within(trained).getAllByRole("link")).toHaveLength(3);
  });

  it("draws what the model feeds from the declared lineage", async () => {
    const { server } = renderLineage();

    const feeds = await screen.findByRole("region", { name: "Feeds" });
    expect(
      await within(feeds).findByRole("region", { name: "What gold.churn_model feeds" }),
    ).toBeInTheDocument();
    expect(within(feeds).getAllByText("churn_scores").length).toBeGreaterThan(0);
    expect(within(feeds).getByText("Showing 1 step downstream.")).toBeInTheDocument();
    // The list names the model itself as the model, not as a table.
    expect(within(feeds).getByText("(this model)", { exact: false })).toBeInTheDocument();
    expect(within(feeds).queryByText("(this table)", { exact: false })).toBeNull();
    const asked = server.sent.find((request) => request.path.startsWith(LINEAGE_PATH));
    expect(asked?.path).toBe(
      `${LINEAGE_PATH}?node=gold.churn_model&direction=down&depth=2&limit=500`,
    );
  });

  it("says the model feeds nothing declared", async () => {
    renderLineage({
      [`GET ${LINEAGE_PATH}`]: {
        status: 200,
        body: { nodes: [MODEL], edges: [], next_cursor: null },
      },
    });

    const feeds = await screen.findByRole("region", { name: "Feeds" });
    expect(
      await within(feeds).findByText("No asset the project declares reads this model."),
    ).toBeInTheDocument();
  });

  it("groups the version's scoring runs with their table, pointer and time", async () => {
    const { server } = renderLineage();

    const scored = await screen.findByRole("table", { name: "Scored by" });
    const rows = within(scored).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    const newest = rows[0] as HTMLElement;
    expect(within(newest).getByRole("link", { name: "Run 9c8b7a6d" })).toHaveAttribute(
      "href",
      "/jobs/prod/runs/9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
    );
    expect(within(newest).getByRole("link", { name: "gold.churn_scores" })).toBeInTheDocument();
    expect(within(newest).getByText("Champion")).toBeInTheDocument();
    expect(within(newest).getByText("1 column needs a look")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Scoring runs of the last 30 days that judged drift; a scoring set with drift switched off is not listed.",
      ),
    ).toBeInTheDocument();
    expect(server.sent.map((request) => request.path)).toContain(
      `${MODEL_API}/drift?limit=1000&version=7&kind=feature`,
    );
  });

  it("names a prediction table the reader may not read as such", async () => {
    renderLineage();

    const scored = await screen.findByRole("table", { name: "Scored by" });
    const earlier = within(scored).getAllByRole("row")[2] as HTMLElement;
    expect(within(earlier).getByText("No table you may read")).toBeInTheDocument();
    expect(within(earlier).queryAllByRole("link")).toHaveLength(1);
  });

  it("says when no scoring run judged drift in 30 days", async () => {
    renderLineage({ [`GET ${MODEL_API}/drift`]: pageOf([]) });

    expect(
      await screen.findByText(
        "No scoring run judged this version's drift in the last 30 days. A scoring set with drift switched off leaves no trace here.",
      ),
    ).toBeInTheDocument();
  });

  it("says when the record names no training table, the drawing is cut and a run is not named", async () => {
    renderLineage({
      [`GET ${MODEL_API}/versions/7`]: { status: 200, body: aVersion(7) },
      [`GET ${LINEAGE_PATH}`]: { ...FEEDS, body: { ...FEEDS.body, next_cursor: "n2" } },
      [`GET ${MODEL_API}/drift`]: pageOf([aDriftResult({ run_id: null })]),
    });

    expect(
      await screen.findByText(
        "The record names no table you may read that this version was trained on.",
      ),
    ).toBeInTheDocument();
    const feeds = screen.getByRole("region", { name: "Feeds" });
    expect(
      await within(feeds).findByText("Showing the first 500 nodes downstream."),
    ).toBeInTheDocument();
    const scored = await screen.findByRole("table", { name: "Scored by" });
    expect(within(scored).getAllByRole("row")).toHaveLength(2);
    expect(within(scored).queryByRole("link", { name: /^Run / })).toBeNull();
  });

  it("says only the newest runs are listed when more results exist than one read holds", async () => {
    renderLineage({
      [`GET ${MODEL_API}/drift`]: pageOf(
        [
          aDriftResult({ state: "fired" }),
          aDriftResult({ run_id: EARLIER_RUN, observed_at: "2026-12-10T05:00:00Z" }),
        ],
        "c2",
      ),
    });

    const scored = await screen.findByRole("table", { name: "Scored by" });
    // The earlier run may go on past the read, so it is not counted short.
    expect(within(scored).getAllByRole("row")).toHaveLength(2);
    expect(within(scored).getByText("1 column needs a look")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Only the newest scoring runs are listed: the version's drift results of the last 30 days are more than one read holds.",
      ),
    ).toBeInTheDocument();
  });

  it("says only that the list is cut when the one run read may go on past the read", async () => {
    renderLineage({
      [`GET ${MODEL_API}/drift`]: pageOf([aDriftResult({ state: "fired" })], "c2"),
    });

    expect(
      await screen.findByText(
        "Only the newest scoring runs are listed: the version's drift results of the last 30 days are more than one read holds.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Scored by" })).toBeNull();
  });

  it("lists a run that wrote two prediction tables once per table", async () => {
    renderLineage({
      [`GET ${MODEL_API}/drift`]: pageOf([
        aDriftResult({ state: "fired" }),
        aDriftResult({ column: "plan", table: null }),
      ]),
    });

    const scored = await screen.findByRole("table", { name: "Scored by" });
    const rows = within(scored).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("gold.churn_scores");
    expect(rows[0]).toHaveTextContent("1 column needs a look");
    expect(rows[1]).toHaveTextContent("No table you may read");
    expect(rows[1]).toHaveTextContent("None needs a look");
  });

  it("says when the scoring runs or the lineage could not be read", async () => {
    renderLineage({
      [`GET ${MODEL_API}/drift`]: { status: 500, body: { detail: "Down." } },
      [`GET ${LINEAGE_PATH}`]: { status: 503, body: { detail: "The walk ran past its time." } },
    });

    expect(await screen.findAllByRole("button", { name: "Try again" })).toHaveLength(2);
  });
});
