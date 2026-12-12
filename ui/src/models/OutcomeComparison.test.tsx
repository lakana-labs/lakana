import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18next from "i18next";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { ModelComparisonOut } from "../api/models";
import type { ResultPageOut } from "../api/table";
import { MeContext } from "../shell/me";
import {
  GROUP_COLUMNS,
  GROUP_ROWS,
  GROUPS,
  METRIC_COLUMNS,
  METRIC_ROWS,
  METRICS,
  MODEL_API,
  modelRoutes,
  rowsPage,
} from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";
import { permissions, QUERIES_PATH, QUERY_ID, queryStatus } from "../test/table";
import { AreaScreen } from "./ModelsScreen";
import { comparisonStateWord, groupsTable, metricsTable } from "./outcomes";

const PAGE = "/models/prod/gold/churn_model";
const TABLES = "/api/v1/environments/prod/namespaces/gold/tables";

/**
 * The routes a table's preview needs: the right to run queries, the run and its page.
 *
 * @param table - The table's name in `gold`.
 * @param page - The rows.
 * @param over - Routes that differ.
 * @returns The routes.
 */
function previewRoutes(
  table: string,
  page: ResultPageOut,
  over: Record<string, FakeRoute> = {},
): Record<string, FakeRoute> {
  return {
    "GET /api/v1/principals/ana.nowak/permissions": {
      status: 200,
      body: permissions("ana.nowak", ["SUBMIT_QUERY"]),
    },
    [`POST ${TABLES}/${table}/preview`]: { status: 202, body: { query_id: QUERY_ID } },
    [`GET ${QUERIES_PATH}/${QUERY_ID}`]: { status: 200, body: queryStatus("SUCCEEDED") },
    [`GET ${QUERIES_PATH}/${QUERY_ID}/result`]: { status: 200, body: page },
    ...over,
  };
}

/**
 * Renders the Compare page of `gold.churn_model` for `ana.nowak`, with comparison tables.
 *
 * @param comparisons - The tables the route lists.
 * @param routes - Routes that differ.
 * @param truncated - Whether the route says its search was cut.
 * @param at - The address; the Compare page by default.
 * @returns The fake server.
 */
function renderCompare(
  comparisons: readonly ModelComparisonOut[],
  routes: Record<string, FakeRoute> = {},
  truncated = false,
  at = `${PAGE}/compare`,
) {
  const server = fakeServer(
    modelRoutes({
      [`GET ${MODEL_API}/comparisons`]: {
        status: 200,
        body: { items: comparisons, next_cursor: null, truncated },
      },
      ...routes,
    }),
  );
  const router = createMemoryRouter([{ path: "/models/*", element: <AreaScreen /> }], {
    initialEntries: [at],
  });
  render(
    <MeContext
      value={{
        name: "ana.nowak",
        admin: false,
        mayDeploy: false,
        picture: null,
        noAccessYet: false,
      }}
    >
      <RouterProvider router={router} />
    </MeContext>,
  );
  return server;
}

/**
 * Presses Show on a comparison table's panel.
 *
 * @param table - The table's dotted name.
 */
async function show(table: string): Promise<void> {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: `Show the rows of ${table}` }));
}

/**
 * The text of each row of a table, heads included.
 *
 * @param name - The table's name.
 * @returns The rows' texts.
 */
async function rowsOf(name: string): Promise<(string | null)[]> {
  const table = await screen.findByRole("table", { name });
  return within(table)
    .getAllByRole("row")
    .map((row) => row.textContent);
}

describe("outcomes on the Compare page", () => {
  it("pivots a compare table into metrics by pointer", async () => {
    renderCompare([METRICS], previewRoutes("churn_comparison", METRIC_ROWS));

    expect(await screen.findByRole("heading", { level: 2, name: "On outcomes" })).toBeVisible();
    // A panel, as Metrics and Params are.
    expect(screen.getByRole("region", { name: "On outcomes" })).toHaveClass("flat-panel");
    expect(await screen.findByRole("link", { name: "gold.churn_comparison" })).toHaveAttribute(
      "href",
      "/catalog/prod/gold/churn_comparison",
    );
    expect(screen.getByText("Metrics by pointer or version")).toBeInTheDocument();
    await show("gold.churn_comparison");
    expect(await rowsOf("gold.churn_comparison: metrics")).toEqual([
      "MetricPredictionchampionchallengerRows (champion)Rows (challenger)",
      "aucchurn_score0.8420.87148,2105,120",
      "log_losschurn_score0.3510.3348,2105,120",
    ]);
  });

  it("shows each group's rate and the difference with its interval", async () => {
    renderCompare([GROUPS], previewRoutes("churn_ab_result", GROUP_ROWS));

    expect(await screen.findByText("A/B groups")).toBeInTheDocument();
    await show("gold.churn_ab_result");
    const rows = await rowsOf("gold.churn_ab_result: groups");
    expect(rows[0]).toBe("GroupCompared rowsStill openMissingValueDifferenceIntervalRelativeState");
    expect(rows[2]).toBe("challenger1,0004030.094-0.018-0.037 to 0.001-16.07%Enough rows");
  });

  it("shows no interval for a group with too few rows", async () => {
    renderCompare([GROUPS], previewRoutes("churn_ab_result", GROUP_ROWS));

    await show("gold.churn_ab_result");
    const rows = await rowsOf("gold.churn_ab_result: groups");
    expect(rows[3]).toBe("holdout21200.095–No value–No interval–No valueToo few rows to compare");
    expect(rows[1]).toContain("–No interval");
  });

  it("says only the first 100 rows are shown", async () => {
    const many = rowsPage(
      GROUP_COLUMNS,
      Array.from({ length: 100 }, (_, index) => [
        `segment_${String(index)}`,
        "40",
        "0",
        "0",
        0.1,
        null,
        null,
        null,
        null,
        "ok",
      ]),
      { row_count: 100 },
    );
    renderCompare([GROUPS], previewRoutes("churn_ab_result", many));

    await show("gold.churn_ab_result");
    expect(
      await screen.findByText(
        /Showing the first 100 rows; open the table's Preview for the rest\./u,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Open the Preview of gold.churn_ab_result" }),
    ).toHaveAttribute("href", "/catalog/prod/gold/churn_ab_result/preview");
  });

  it("shows a masked value column as masked", async () => {
    const masked = rowsPage(METRIC_COLUMNS, [["champion", "churn_score", "auc", null, "48210"]], {
      masked_columns: [{ table: "gold.churn_comparison", column: "value" }],
    });
    renderCompare([METRICS], previewRoutes("churn_comparison", masked));

    await show("gold.churn_comparison");
    const rows = await rowsOf("gold.churn_comparison: metrics");
    expect(rows[1]).toBe("aucchurn_scoreMaskedMasked for you48,210");
  });

  it("marks masked metric, prediction and group columns too, and names every masked column", async () => {
    const masked = rowsPage(METRIC_COLUMNS, [[null, null, null, 0.84, "48210"]], {
      masked_columns: ["model_pointer", "metric", "prediction"].map((column) => ({
        table: "gold.churn_comparison",
        column,
      })),
    });
    renderCompare([METRICS], previewRoutes("churn_comparison", masked));

    await show("gold.churn_comparison");
    expect(await rowsOf("gold.churn_comparison: metrics")).toEqual([
      "MetricPredictionMaskedMasked for youRows (Masked)",
      "MaskedMasked for youMaskedMasked for you0.8448,210",
    ]);
    expect(screen.getByText("Masked for you:").closest("p")).toHaveTextContent(
      "Masked for you: model_pointer, metric, prediction",
    );
    cleanup();

    const group = rowsPage(
      GROUP_COLUMNS,
      [[null, "9000", "310", "12", 0.112, null, null, null, null, "ok"]],
      {
        masked_columns: [{ table: "gold.churn_ab_result", column: "ab_group" }],
      },
    );
    renderCompare([GROUPS], previewRoutes("churn_ab_result", group));
    await show("gold.churn_ab_result");
    const rows = await rowsOf("gold.churn_ab_result: groups");
    expect(rows[1]).toMatch(/^MaskedMasked for you9,000/u);
  });

  it("says when the masked columns were not all named", async () => {
    const unknown = rowsPage(METRIC_COLUMNS, METRIC_ROWS.rows, { masked_columns: null });
    renderCompare([METRICS], previewRoutes("churn_comparison", unknown));

    await show("gold.churn_comparison");
    expect(
      await screen.findByText(
        "This read does not name every column masked for you, so a value here may be masked.",
      ),
    ).toBeInTheDocument();
    cleanup();

    const cut = rowsPage(METRIC_COLUMNS, METRIC_ROWS.rows, {
      masked_columns: [{ table: "gold.churn_comparison", column: "value" }],
      masked_columns_cut: 2,
    });
    renderCompare([METRICS], previewRoutes("churn_comparison", cut));
    await show("gold.churn_comparison");
    expect((await screen.findByText("Masked for you:")).closest("p")).toHaveTextContent(
      "Masked for you: value and 2 more",
    );
    expect(
      screen.getByText(
        "This read does not name every column masked for you, so a value here may be masked.",
      ),
    ).toBeInTheDocument();
  });

  it("names the table on its Hide button", async () => {
    renderCompare([METRICS], previewRoutes("churn_comparison", METRIC_ROWS));

    await show("gold.churn_comparison");
    expect(
      await screen.findByRole("button", { name: "Hide the rows of gold.churn_comparison" }),
    ).toHaveAttribute("aria-expanded", "true");
  });

  it("explains a refused preview with the next step", async () => {
    const server = renderCompare([METRICS], {
      "GET /api/v1/principals/ana.nowak/permissions": {
        status: 200,
        body: permissions("ana.nowak", []),
      },
    });

    await show("gold.churn_comparison");
    expect(
      await screen.findByText(
        "Showing the rows runs a query as you, which needs the right to run queries in prod.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Ask an administrator for the Analyst role there, or open the table in the Catalog.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "gold.churn_comparison" })).toBeInTheDocument();
    expect(server.sent.some((sent) => sent.path.endsWith("/preview"))).toBe(false);
  });

  it("says the table is gone when the preview finds no table", async () => {
    const server = renderCompare(
      [METRICS],
      previewRoutes("churn_comparison", METRIC_ROWS, {
        [`POST ${TABLES}/churn_comparison/preview`]: {
          status: 404,
          body: { type: "NotFoundError", detail: "No table gold.churn_comparison in prod." },
        },
      }),
    );

    await show("gold.churn_comparison");
    expect(await screen.findByText(/This table is gone; refresh the list\./u)).toBeInTheDocument();
    const reads = (): number =>
      server.sent.filter((sent) => sent.path.startsWith(`${MODEL_API}/comparisons`)).length;
    expect(reads()).toBe(1);
    await userEvent.setup().click(screen.getByRole("button", { name: "Refresh the list" }));
    expect(reads()).toBe(2);
  });

  it("says how a comparison is found when none is, without telling why", async () => {
    // The same answer for no table and for a reader who sees no asset: neither is told apart.
    renderCompare([]);

    expect(
      await screen.findByText(
        "No comparison table was found among the tables you may read downstream of this model.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Write one/u)).toBeNull();
    expect(screen.getByRole("link", { name: "Comparing versions" })).toHaveAttribute(
      "href",
      "https://lakana-labs.github.io/lakana/reference/models/#comparing-versions",
    );
    expect(screen.getByRole("link", { name: "Comparing the groups" })).toHaveAttribute(
      "href",
      "https://lakana-labs.github.io/lakana/reference/models/#comparing-the-groups",
    );
  });

  it("brings the outcomes into view when the address asks for them", async () => {
    // jsdom does not scroll: the test lends the element the method, then takes it back.
    const scrolled = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      value: scrolled,
      configurable: true,
    });
    try {
      renderCompare([METRICS], {}, false, `${PAGE}/compare#outcomes`);
      expect(
        await screen.findByRole("link", { name: "gold.churn_comparison" }),
      ).toBeInTheDocument();
      expect(scrolled).toHaveBeenCalledWith({ block: "start" });
    } finally {
      Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    }
  });

  it("says when the search stopped before every table", async () => {
    renderCompare([METRICS], {}, true);

    expect(
      await screen.findByText(
        "The search looked at the first 50 tables downstream of the model; a comparison further away may be missing.",
      ),
    ).toBeInTheDocument();
  });

  it("shows a comparison kind it does not know by its table only", async () => {
    renderCompare([{ ...METRICS, kind: "calibration" as ModelComparisonOut["kind"] }]);

    expect(await screen.findByRole("link", { name: "gold.churn_comparison" })).toBeInTheDocument();
    expect(screen.getByText("calibration")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Show the rows/u })).toBeNull();
  });
});

describe("the outcome tables' shapes", () => {
  it("leaves a head without a row empty and joins several by values", () => {
    const page = rowsPage(
      [["segment", "string"], ["model_pointer", "string"], ...METRIC_COLUMNS.slice(1)],
      [
        ["web", "champion", "churn_score", "auc", 0.8, "10"],
        ["app", "challenger", "churn_score", "recall", "0.5", "7"],
      ],
    );
    expect(metricsTable(page, ["segment", "model_pointer"])).toEqual({
      heads: ["web · champion", "app · challenger"],
      rows: [
        {
          metric: "auc",
          prediction: "churn_score",
          values: [0.8, undefined],
          rows: [10, undefined],
        },
        {
          metric: "recall",
          prediction: "churn_score",
          values: [undefined, 0.5],
          rows: [undefined, 7],
        },
      ],
    });
    expect(groupsTable(GROUP_ROWS, ["ab_group"])[2]).toMatchObject({
      group: "holdout",
      rows: 21,
      lower: null,
      state: "too_few",
    });
  });

  it("words the states it knows and keeps one it does not as sent", () => {
    const t = i18next.getFixedT("en");
    expect(comparisonStateWord(t, "ok")).toBe("Enough rows");
    expect(comparisonStateWord(t, "too_few")).toBe("Too few rows to compare");
    expect(comparisonStateWord(t, "underpowered")).toBe("underpowered");
  });
});
