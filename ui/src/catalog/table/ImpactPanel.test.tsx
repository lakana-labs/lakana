import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { GraphNodeOut, GraphOut } from "../../api";
import type { ImpactReasonCode } from "../../api/table";
import { expectPending, held } from "../../test/pending";
import { renderShell } from "../../test/render";
import {
  assetNode,
  graphEdge,
  graphNode,
  IMPACT,
  IMPACT_PATH,
  impactNode,
  ROOT,
  TABLE,
} from "../../test/table";

const TAB = "/catalog/prod/gold.sales/fact_sales/lineage";
const ROUTE = `GET ${IMPACT_PATH}`;

/**
 * The panel, once its heading names a count.
 *
 * @param name - The heading.
 * @returns The panel.
 */
async function panel(name: string | RegExp): Promise<HTMLElement> {
  return screen.findByRole("region", { name });
}

/**
 * The row of a list with a name and, where two rows share it, a kind.
 *
 * @param scope - The panel.
 * @param text - The row's name.
 * @param kind - The row's kind, in words.
 * @returns The row.
 */
function row(scope: HTMLElement, text: string, kind?: string): HTMLElement {
  const rows = within(scope)
    .getAllByText(text)
    .map((name) => name.closest("tr") as HTMLElement)
    .filter((one) => kind === undefined || cells(one)[1] === kind);
  expect(rows).toHaveLength(1);
  return rows[0] as HTMLElement;
}

/**
 * The texts of a row's cells.
 *
 * @param one - The row.
 * @returns The texts.
 */
function cells(one: HTMLElement): string[] {
  return [...one.querySelectorAll("td")].map((cell) => cell.textContent);
}

/**
 * A table downstream of the fact table, for long answers.
 *
 * @param at - Its number, in its name.
 * @returns The node.
 */
function downstream(at: number): GraphNodeOut {
  return impactNode(
    graphNode("table", `gold.sales.daily_${String(at)}`, 2),
    "downstream_of",
    "gold.sales.fact_sales",
  );
}

describe("ImpactPanel", () => {
  it("lists what depends on the table, each with why, rows opening their object", async () => {
    const { server } = renderShell(TAB);

    const shown = await panel("If this table changes: 6 things depend on it");

    expect(server.sent.map((request) => request.path)).toContain(
      `${IMPACT_PATH}?node=table%3A${TABLE.uuid}`,
    );
    const job = row(shown, "analytics/daily_sales_rollup");
    expect(within(job).getByRole("link")).toHaveAttribute(
      "href",
      "/jobs/prod/job/analytics/daily_sales_rollup",
    );
    expect(cells(job).slice(1, 3)).toEqual(["Job", "Runs gold.sales.daily_sales"]);
    expect(
      within(row(shown, "gold.sales.fact_sales/amount_positive")).getByRole("link"),
    ).toHaveAttribute("href", "/catalog/prod/gold.sales/fact_sales/health");
    expect(
      within(row(shown, "Row filter on gold.sales.fact_sales")).getByRole("link"),
    ).toHaveAttribute("href", "/catalog/prod/gold.sales/fact_sales/access");
    for (const kind of ["Asset", "Table"]) {
      expect(within(row(shown, "gold.sales.daily_sales", kind)).getByRole("link")).toHaveAttribute(
        "href",
        "/catalog/prod/gold.sales/daily_sales",
      );
    }
    const term = row(shown, "revenue");
    expect(within(term).queryByRole("link")).toBeNull();
    expect(within(term).getByText("revenue")).toHaveClass("row-name");
    expect(within(term).getByText("revenue").tagName).toBe("SPAN");
    expect(cells(term).slice(1, 3)).toEqual(["Glossary term", "Links gold.sales.fact_sales"]);
    // The table itself and its own columns are the subject, not what depends on it.
    expect(within(shown).queryByText("gold.sales.fact_sales")).toBeNull();
    expect(within(shown).queryByText("gold.sales.fact_sales.sale_id")).toBeNull();
    expect(within(shown).queryByText("May use this column")).toBeNull();
  });

  it("shows a kind and a reason it does not know as the server sent them", async () => {
    renderShell(TAB, {
      routes: {
        [ROUTE]: {
          status: 200,
          body: {
            nodes: [
              ROOT,
              graphNode("feature" as GraphNodeOut["kind"], "gold.sales.store_features", 1, {
                reason: "serves gold.sales.fact_sales",
                reason_code: "serves" as ImpactReasonCode,
                reason_names: "gold.sales.fact_sales",
              }),
              graphNode("table", "gold.sales.weekly", 1),
            ],
            edges: [],
            next_cursor: null,
          } satisfies GraphOut,
        },
      },
    });

    const shown = await panel("If this table changes: 2 things depend on it");

    const feature = row(shown, "gold.sales.store_features");
    expect(cells(feature).slice(1, 3)).toEqual(["feature", "serves gold.sales.fact_sales"]);
    expect(within(feature).queryByRole("link")).toBeNull();
    // A node without a reason leaves the cell empty rather than guessing one.
    expect(cells(row(shown, "gold.sales.weekly"))[2]).toBe("");
  });

  it("counts the first page and appends the next with Show more", async () => {
    const asset = assetNode("gold.sales.daily_1", 3);
    const first: GraphOut = {
      nodes: [ROOT, ...Array.from({ length: 499 }, (_, at) => downstream(at + 1))],
      // The asset's builds edge came with the table it builds, on the first page.
      edges: [graphEdge("builds", asset, downstream(1))],
      next_cursor: "c2",
    };
    const second: GraphOut = {
      nodes: [impactNode(asset, "reads", "gold.sales.daily_2")],
      edges: [],
      next_cursor: null,
    };
    const next = held();
    const { server, user } = renderShell(TAB, {
      routes: {
        [ROUTE]: (request) =>
          request.path.includes("cursor=c2") ? next.route() : { status: 200, body: first },
      },
    });

    const shown = await panel("If this table changes: the first 499 things that depend on it");
    const more = within(shown).getByRole("button", { name: "Show more" });
    await user.click(more);
    expectPending(more);
    next.release({ status: 200, body: second });

    await panel("If this table changes: 500 things depend on it");
    expect(server.sent.map((request) => request.path)).toContain(
      `${IMPACT_PATH}?node=table%3A${TABLE.uuid}&cursor=c2`,
    );
    const assetRow = row(shown, "gold.sales.daily_1", "Asset");
    expect(within(assetRow).getByRole("link")).toHaveAttribute(
      "href",
      "/catalog/prod/gold.sales/daily_1",
    );
    // The focus moves to the first new row, since Show more is gone.
    await waitFor(() => {
      expect(within(assetRow).getByRole("link")).toHaveFocus();
    });
    expect(within(shown).queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("says why the next page could not be read, and reads it again", async () => {
    let failing = true;
    const { user } = renderShell(TAB, {
      routes: {
        [ROUTE]: (request) => {
          if (!request.path.includes("cursor=")) {
            return { status: 200, body: { ...IMPACT, next_cursor: "c2" } };
          }
          return failing
            ? { status: 503, body: { detail: "The walk ran past its time. Try again shortly." } }
            : {
                status: 200,
                body: {
                  nodes: [
                    impactNode(graphNode("term", "margin", 1), "links", "gold.sales.fact_sales"),
                  ],
                  edges: [],
                  next_cursor: null,
                },
              };
        },
      },
    });

    const shown = await panel("If this table changes: the first 6 things that depend on it");
    await user.click(within(shown).getByRole("button", { name: "Show more" }));

    expect(await within(shown).findByRole("alert")).toHaveTextContent(
      "The walk ran past its time. Try again shortly.",
    );
    expect(within(shown).getByText("revenue")).toBeVisible();
    expect(within(shown).queryByRole("button", { name: "Show more" })).toBeNull();
    // Show more is gone, so the panel's heading holds the focus, not the page's body.
    await waitFor(() => {
      expect(
        within(shown).getByRole("heading", {
          name: "If this table changes: the first 6 things that depend on it",
        }),
      ).toHaveFocus();
    });
    failing = false;
    await user.click(within(shown).getByRole("button", { name: "Try again" }));

    await panel("If this table changes: 7 things depend on it");
    expect(within(shown).queryByRole("alert")).toBeNull();
    // A new row with no page to open takes the focus itself.
    await waitFor(() => {
      expect(row(shown, "margin")).toHaveFocus();
    });
  });

  it("counts nothing in its heading while the first page shows no row but more follows", async () => {
    renderShell(TAB, {
      routes: { [ROUTE]: { status: 200, body: { nodes: [ROOT], edges: [], next_cursor: "c2" } } },
    });

    const shown = await panel("If this table changes");
    expect(await within(shown).findByRole("button", { name: "Show more" })).toBeVisible();
    expect(within(shown).getByRole("heading", { level: 2 })).toHaveTextContent(
      /^If this table changes$/,
    );
    expect(shown).not.toHaveTextContent(/the first 0/);
    expect(within(shown).queryByText("Nothing declared depends on this table.")).toBeNull();
  });

  it("says so when nothing declared depends on the table", async () => {
    renderShell(TAB, {
      routes: {
        [ROUTE]: {
          status: 200,
          body: {
            nodes: [ROOT, IMPACT.nodes[1] as GraphNodeOut],
            edges: [],
            next_cursor: null,
          } satisfies GraphOut,
        },
      },
    });

    const shown = await panel("If this table changes");

    // The heading is the same while the list is read, so wait for the answer.
    expect(await within(shown).findByText("Nothing declared depends on this table.")).toBeVisible();
    expect(within(shown).queryByRole("table")).toBeNull();
    expect(within(shown).queryByRole("button")).toBeNull();
  });

  it("says why the read failed, with Try again", async () => {
    const first = held();
    let asked = 0;
    const { server, user } = renderShell(TAB, {
      routes: {
        [ROUTE]: () => {
          asked += 1;
          return asked === 1 ? first.route() : { status: 200, body: IMPACT };
        },
      },
    });

    const shown = await panel("If this table changes");
    expect(within(shown).getByRole("status")).toHaveTextContent("Reading what depends on it…");
    first.release({
      status: 503,
      body: { detail: "The walk ran past its time. Try again shortly." },
    });
    expect(await within(shown).findByRole("alert")).toHaveTextContent(
      "The walk ran past its time. Try again shortly.",
    );
    // The lineage above it still reads and draws.
    expect(await screen.findByRole("region", { name: "Lineage of fact_sales" })).toBeVisible();
    await user.click(within(shown).getByRole("button", { name: "Try again" }));

    await panel("If this table changes: 6 things depend on it");
    expect(server.sent.filter((request) => request.path.startsWith(IMPACT_PATH))).toHaveLength(2);
    expect(within(shown).queryByRole("alert")).toBeNull();
  });
});
