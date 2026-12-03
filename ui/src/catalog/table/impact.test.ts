import i18next from "i18next";
import { describe, expect, it } from "vitest";

import type { GraphNodeOut } from "../../api";
import type { ImpactReasonCode } from "../../api/table";
import { assetNode, graphEdge, graphNode, IMPACT, impactNode, ROOT } from "../../test/table";
import { builtTables, impactGroups, impactName, impactReason, impactTarget } from "./impact";

const t = i18next.t.bind(i18next);

const NONE: ReadonlyMap<string, string> = new Map();

/**
 * Where a node opens in prod, with no asset built.
 *
 * @param node - The node.
 * @param built - The tables the answer's assets build.
 * @returns The path, or null.
 */
function target(node: GraphNodeOut, built = NONE): string | null {
  return impactTarget(node, "prod", built);
}

describe("impactGroups", () => {
  it("drops the start, its table at distance 0 and its own columns, and splits what may use it", () => {
    const column = impactNode(
      graphNode("column", "gold.sales.fact_sales.store_id", 1),
      "key_column",
      "gold.sales.fact_sales",
    );
    const sure = impactNode(
      graphNode("table", "gold.sales.daily_sales", 1),
      "downstream_of",
      "gold.sales.fact_sales",
    );
    const may = impactNode(
      graphNode("check", "gold.sales.fact_sales/amount_positive", 1),
      "checks",
      "gold.sales.fact_sales",
      { may_use: true },
    );
    const own = impactNode(
      graphNode("column", "gold.sales.fact_sales.sale_id", 1),
      "column_of",
      "gold.sales.fact_sales",
    );

    const groups = impactGroups([ROOT, column, own, sure, may]);

    expect(groups.sure).toEqual([sure]);
    expect(groups.mayUse).toEqual([may]);
  });

  it("keeps the server's order", () => {
    const groups = impactGroups(IMPACT.nodes);

    expect(groups.sure.map((node) => node.kind)).toEqual([
      "asset",
      "table",
      "job",
      "check",
      "row_filter",
      "term",
    ]);
    expect(groups.mayUse).toEqual([]);
  });
});

describe("impactTarget", () => {
  it("opens a table's page", () => {
    expect(target(graphNode("table", "gold.sales.daily_sales", 1))).toBe(
      "/catalog/prod/gold.sales/daily_sales",
    );
  });

  it("opens a column's table on its Columns tab", () => {
    expect(target(graphNode("column", "gold.dim_store.store_id", 1))).toBe(
      "/catalog/prod/gold/dim_store/columns",
    );
  });

  it("opens a job's page, its name without the repository", () => {
    const job = graphNode("job", "analytics/daily_sales", 1, { repository: "analytics" });

    expect(target(job)).toBe("/jobs/prod/job/analytics/daily_sales");
  });

  it("opens a connection's page", () => {
    expect(target(graphNode("connection", "pg-sales", 1))).toBe("/connections/prod/pg-sales");
  });

  it("opens the Overview of the table an asset builds", () => {
    const asset = assetNode("gold.sales.daily_sales", 1);

    expect(target(asset, new Map([[asset.id, "gold.sales.daily_sales"]]))).toBe(
      "/catalog/prod/gold.sales/daily_sales",
    );
    expect(target(asset)).toBeNull();
  });

  it("opens a check's table on its Health tab", () => {
    const check = graphNode("check", "gold.sales.fact_sales/amount_positive", 1, {
      table: "gold.sales.fact_sales",
    });

    expect(target(check)).toBe("/catalog/prod/gold.sales/fact_sales/health");
  });

  it("opens a reference's table on its References tab", () => {
    const reference = graphNode(
      "reference",
      "gold.sales.fact_sales.store_id → gold.dim_store.store_id",
      1,
      {
        table: "gold.sales.fact_sales",
        column: "store_id",
      },
    );

    expect(target(reference)).toBe("/catalog/prod/gold.sales/fact_sales/references");
  });

  it("opens a measure's table on its Columns tab", () => {
    const measure = graphNode("measure", "gold.sales.fact_sales.amount", 1, {
      table: "gold.sales.fact_sales",
      column: "amount",
    });

    expect(target(measure)).toBe("/catalog/prod/gold.sales/fact_sales/columns");
  });

  it("opens a row filter's and a column mask's table on its Access tab", () => {
    const filter = graphNode("row_filter", "row filter on gold.sales.fact_sales", 1, {
      table: "gold.sales.fact_sales",
    });
    const mask = graphNode(
      "column_mask",
      "column mask on gold.sales.fact_sales.customer_email",
      1,
      {
        table: "gold.sales.fact_sales",
        column: "customer_email",
      },
    );

    expect(target(filter)).toBe("/catalog/prod/gold.sales/fact_sales/access");
    expect(target(mask)).toBe("/catalog/prod/gold.sales/fact_sales/access");
  });

  it("opens a term on its page", () => {
    expect(target(graphNode("term", "net-revenue", 1))).toBe(
      "/catalog/glossary/net-revenue?env=prod",
    );
  });

  it("opens nothing for a name it cannot split, a job without its repository, or a kind it does not know", () => {
    expect(target(graphNode("table", "nodot", 1))).toBeNull();
    expect(target(graphNode("column", "nodot.id", 1))).toBeNull();
    expect(target(graphNode("check", "orphan/positive", 1))).toBeNull();
    expect(target(graphNode("check", "x/positive", 1, { table: "nodot" }))).toBeNull();
    expect(target(graphNode("job", "daily_sales", 1))).toBeNull();
    expect(
      target(graphNode("job", "other/daily_sales", 1, { repository: "analytics" })),
    ).toBeNull();
    expect(
      target(graphNode("feature" as GraphNodeOut["kind"], "gold.sales.daily_sales", 1)),
    ).toBeNull();
  });
});

describe("builtTables", () => {
  it("names the table each asset builds, from the answer's builds edges", () => {
    const asset = assetNode("gold.sales.daily_sales", 1);
    const daily = graphNode("table", "gold.sales.daily_sales", 1);
    const edges = [
      graphEdge("reads", asset, ROOT),
      graphEdge("builds", asset, daily),
      graphEdge("builds", asset, graphNode("table", "gone.table", 2)),
    ];

    expect(builtTables([ROOT, asset, daily], edges)).toEqual(
      new Map([[asset.id, "gold.sales.daily_sales"]]),
    );
  });
});

describe("impactReason", () => {
  it("words a known reason with the name it names", () => {
    const filter = impactNode(
      graphNode("row_filter", "row filter on gold.sales.fact_sales", 1),
      "filters",
      "gold.sales.fact_sales",
    );

    expect(impactReason(t, filter)).toEqual({ word: "Filters gold.sales.fact_sales" });
  });

  it("words a known reason that names nothing", () => {
    const node = graphNode("table", "gold.x", 1, { reason_code: "downstream_of" });

    expect(impactReason(t, node)).toEqual({ word: "Downstream of " });
  });

  it("falls back to the server's reason for a code it does not know", () => {
    const node = graphNode("table", "gold.x", 1, {
      reason: "feeds the feature store",
      reason_code: "new_code" as ImpactReasonCode,
      reason_names: "gold.x",
    });

    expect(impactReason(t, node)).toEqual({ raw: "feeds the feature store" });
  });

  it("gives nothing without a reason", () => {
    expect(impactReason(t, graphNode("table", "gold.x", 1))).toBeNull();
  });
});

describe("impactName", () => {
  it("words a row filter and a column mask", () => {
    const filter = graphNode("row_filter", "row filter on gold.sales.fact_sales", 1, {
      table: "gold.sales.fact_sales",
    });
    const mask = graphNode(
      "column_mask",
      "column mask on gold.sales.fact_sales.customer_email",
      1,
      {
        table: "gold.sales.fact_sales",
        column: "customer_email",
      },
    );

    expect(impactName(t, filter)).toBe("Row filter on gold.sales.fact_sales");
    expect(impactName(t, mask)).toBe("Column mask on gold.sales.fact_sales.customer_email");
  });

  it("keeps any other name, and the server's name for a filter or mask without its table", () => {
    expect(impactName(t, graphNode("table", "gold.x", 1))).toBe("gold.x");
    expect(impactName(t, graphNode("row_filter", "row filter on gold.x", 1))).toBe(
      "row filter on gold.x",
    );
    expect(
      impactName(t, graphNode("column_mask", "column mask on gold.x.y", 1, { table: "gold.x" })),
    ).toBe("column mask on gold.x.y");
  });
});
