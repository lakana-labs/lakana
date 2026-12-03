import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type JSX, useRef } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import type { GraphNodeOut } from "../../api";
import { graphNode, impactNode } from "../../test/table";
import { ImpactList } from "./ImpactList";
import type { ImpactRead } from "./useImpact";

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
 * @returns What the render hands back, to render it again.
 */
function show(shown: ImpactRead): ReturnType<typeof render> {
  return render(listOf(shown));
}

/**
 * The list of a column in the environment `prod`, inside a router.
 *
 * @param shown - The read.
 * @returns The element.
 */
function listOf(shown: ImpactRead): JSX.Element {
  return (
    <MemoryRouter>
      <Headed shown={shown} />
    </MemoryRouter>
  );
}

/**
 * The list under a heading that takes the focus, as the panel and the dialog give it.
 *
 * @param props - The read.
 * @param props.shown - The read.
 * @returns The heading and the list.
 */
function Headed({ shown }: { readonly shown: ImpactRead }): JSX.Element {
  const heading = useRef<HTMLHeadingElement>(null);
  return (
    <>
      <h2 tabIndex={-1} ref={heading}>
        Used by
      </h2>
      <ImpactList read={shown} environment="prod" subject="column" heading={heading} />
    </>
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

  it("links a term row with a quiet ›", () => {
    const term = impactNode(
      graphNode("term", "net-revenue", 1),
      "links",
      "gold.dim_store.store_id",
    );
    show(read([START, term]));

    const row = screen.getByRole("row", { name: /net-revenue/ });
    expect(within(row).getByRole("link", { name: "net-revenue" })).toHaveAttribute(
      "href",
      "/catalog/glossary/net-revenue?env=prod",
    );
    expect(row).toHaveTextContent("›");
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

  it("puts the focus on the heading when the next page fails, and moves none to rows read later", async () => {
    const user = userEvent.setup();
    const daily = impactNode(
      graphNode("table", "gold.sales.daily_sales", 1),
      "downstream_of",
      "gold.dim_store",
    );
    const weekly = impactNode(
      graphNode("table", "gold.sales.weekly_sales", 2),
      "downstream_of",
      "gold.sales.daily_sales",
    );
    const { rerender } = show(read([START, daily], { more: true }));

    await user.click(screen.getByRole("button", { name: "Show more" }));
    rerender(listOf(read([START, daily], { more: true, loadingMore: true })));
    rerender(listOf(read([START, daily], { more: true, error: "The walk ran past its time." })));

    const heading = screen.getByRole("heading", { name: "Used by" });
    expect(heading).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    rerender(listOf(read([START, daily, weekly])));
    expect(screen.getByRole("link", { name: "gold.sales.weekly_sales" })).not.toHaveFocus();
    expect(heading).toHaveFocus();
  });

  it("puts the focus on the heading when Show more brings no row and no more", async () => {
    const user = userEvent.setup();
    const daily = impactNode(
      graphNode("table", "gold.sales.daily_sales", 1),
      "downstream_of",
      "gold.dim_store",
    );
    const { rerender } = show(read([START, daily], { more: true }));

    await user.click(screen.getByRole("button", { name: "Show more" }));
    rerender(listOf(read([START, daily], { more: true, loadingMore: true })));
    rerender(listOf(read([START, daily])));

    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Used by" })).toHaveFocus();
    expect(document.body).not.toHaveFocus();
  });

  it("keeps the focus on Show more when a page brings no row but more remain", async () => {
    const user = userEvent.setup();
    const daily = impactNode(
      graphNode("table", "gold.sales.daily_sales", 1),
      "downstream_of",
      "gold.dim_store",
    );
    const { rerender } = show(read([START, daily], { more: true }));

    await user.click(screen.getByRole("button", { name: "Show more" }));
    rerender(listOf(read([START, daily], { more: true, loadingMore: true })));
    rerender(listOf(read([START, daily], { more: true })));

    expect(screen.getByRole("button", { name: "Show more" })).toHaveFocus();
  });

  it("puts the focus on the heading while Try again reads the next page, then on its first row", async () => {
    const user = userEvent.setup();
    const daily = impactNode(
      graphNode("table", "gold.sales.daily_sales", 1),
      "downstream_of",
      "gold.dim_store",
    );
    const weekly = impactNode(
      graphNode("table", "gold.sales.weekly_sales", 2),
      "downstream_of",
      "gold.sales.daily_sales",
    );
    let asked = 0;
    const loadMore = (): void => {
      asked += 1;
    };
    const { rerender } = show(
      read([START, daily], { more: true, error: "The walk ran past its time.", loadMore }),
    );

    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(asked).toBe(1);
    expect(screen.getByRole("heading", { name: "Used by" })).toHaveFocus();
    rerender(listOf(read([START, daily], { more: true, loadingMore: true, loadMore })));
    expect(screen.getByRole("heading", { name: "Used by" })).toHaveFocus();
    rerender(listOf(read([START, daily, weekly], { loadMore })));
    expect(screen.getByRole("link", { name: "gold.sales.weekly_sales" })).toHaveFocus();
  });

  it("puts the focus on the heading while Try again reads the first page again", async () => {
    const user = userEvent.setup();
    let reloaded = 0;
    show(
      read(undefined, {
        error: "The walk ran past its time.",
        reload: () => {
          reloaded += 1;
        },
      }),
    );

    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(reloaded).toBe(1);
    expect(screen.getByRole("heading", { name: "Used by" })).toHaveFocus();
  });
});
