import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { GraphNodeOut } from "../../api";
import { graphNode, impactNode } from "../../test/table";
import { ImpactList } from "./ImpactList";
import type { ImpactRead } from "./useImpact";

vi.mock("./TableContext", () => ({
  useTableData: () => ({ ref: { environment: "prod", namespace: "gold", name: "dim_store" } }),
}));

/** A column of `gold.dim_store` as the start of a column's impact. */
const START = graphNode("column", "gold.dim_store.store_id", 0);

/**
 * A finished read of one page.
 *
 * @param nodes - The nodes, the start first.
 * @param overrides - The fields that differ.
 * @returns The read.
 */
function read(
  nodes: readonly GraphNodeOut[] | undefined,
  overrides: Partial<ImpactRead> = {},
): ImpactRead {
  return {
    nodes,
    edges: [],
    more: false,
    loadingMore: false,
    error: null,
    loadMore: () => undefined,
    reload: () => undefined,
    ...overrides,
  };
}

/**
 * Renders the list of a column.
 *
 * @param shown - The read.
 */
function show(shown: ImpactRead): void {
  render(
    <MemoryRouter>
      <ImpactList read={shown} subject="column" />
    </MemoryRouter>,
  );
}

describe("ImpactList", () => {
  it("lists what only may use a column in its own group, with why", () => {
    const reference = impactNode(
      graphNode("reference", "gold.sales.fact_sales.store_id → gold.dim_store.store_id", 1, {
        table: "gold.sales.fact_sales",
        column: "store_id",
      }),
      "references",
      "gold.dim_store.store_id",
    );
    const check = impactNode(
      graphNode("check", "gold.dim_store/store_open", 1, { table: "gold.dim_store" }),
      "checks",
      "gold.dim_store",
      { may_use: true },
    );
    show(read([START, reference, check]));

    const sure = screen.getByRole("region", { name: "What depends on it" });
    expect(within(sure).getByRole("link")).toHaveAttribute(
      "href",
      "/catalog/prod/gold.sales/fact_sales/references",
    );
    expect(screen.getByRole("heading", { level: 3, name: "May use this column" })).toBeVisible();
    expect(screen.getByText(/do not name the column, but may read it/)).toBeVisible();
    const may = screen.getByRole("region", { name: "What may use it" });
    expect(within(may).getByRole("link", { name: "gold.dim_store/store_open" })).toHaveAttribute(
      "href",
      "/catalog/prod/gold/dim_store/health",
    );
    expect(within(may).getByRole("row", { name: /store_open/ })).toHaveTextContent(
      "Checks gold.dim_store",
    );
  });

  it("shows only the group that may use it when nothing surely does", () => {
    const daily = impactNode(
      graphNode("table", "gold.sales.daily_sales", 2),
      "downstream_of",
      "gold.dim_store",
      {
        may_use: true,
      },
    );
    show(read([START, daily]));

    expect(screen.queryByRole("region", { name: "What depends on it" })).toBeNull();
    expect(screen.getByRole("region", { name: "What may use it" })).toBeVisible();
    expect(screen.queryByText("Nothing declared depends on this column.")).toBeNull();
  });

  it("says so when nothing declared depends on the column", () => {
    show(read([START]));

    expect(screen.getByText("Nothing declared depends on this column.")).toBeVisible();
  });

  it("says nothing is missing while the first page of a long answer is empty but more follows", () => {
    show(read([START], { more: true }));

    expect(screen.queryByText("Nothing declared depends on this column.")).toBeNull();
    expect(screen.getByRole("button", { name: "Show more" })).toBeVisible();
  });

  it("says it reads until the first page arrives", () => {
    show(read(undefined));

    expect(screen.getByRole("status")).toHaveTextContent("Reading what depends on it…");
  });
});
