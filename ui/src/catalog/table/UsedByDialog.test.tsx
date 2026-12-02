import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { GraphOut } from "../../api";
import { renderShell } from "../../test/render";
import { graphNode, IMPACT_PATH, impactNode, permissions } from "../../test/table";

/** The Columns tab with the dialog of `store_id` open. */
const PAGE = "/catalog/prod/gold.sales/fact_sales/columns?usedBy=store_id";

/** The permissions of a reader who may only read. */
const ROUTES = {
  "GET /api/v1/principals/admin/permissions": {
    status: 200,
    body: permissions("admin", ["READ_TABLE", "SUBMIT_QUERY"]),
  },
};

/** The start of the column's impact. */
const START = graphNode("column", "gold.sales.fact_sales.store_id", 0);

/**
 * Opens the Columns tab with the dialog of `store_id`, the impact read answering `answer`.
 *
 * @param answer - The impact answer.
 * @returns The dialog.
 */
async function dialogWith(answer: GraphOut): Promise<HTMLElement> {
  renderShell(PAGE, {
    routes: { ...ROUTES, [`GET ${IMPACT_PATH}`]: { status: 200, body: answer } },
  });
  return screen.findByRole("dialog", { name: "What uses store_id" });
}

describe("UsedByDialog", () => {
  it("shows what may use the column in its own group, with why", async () => {
    const reference = impactNode(
      graphNode("reference", "gold.sales.fact_sales.store_id → gold.dim_store.store_id", 1, {
        table: "gold.sales.fact_sales",
        column: "store_id",
      }),
      "references",
      "gold.sales.fact_sales.store_id",
    );
    const check = impactNode(
      graphNode("check", "gold.sales.fact_sales/store_open", 1, {
        table: "gold.sales.fact_sales",
      }),
      "checks",
      "gold.sales.fact_sales",
      { may_use: true },
    );
    const dialog = await dialogWith({
      nodes: [START, reference, check],
      edges: [],
      next_cursor: null,
    });

    const sure = await within(dialog).findByRole("region", { name: "What depends on it" });
    expect(within(sure).getByRole("row", { name: /store_id → gold\.dim_store/ })).toHaveTextContent(
      "References gold.sales.fact_sales.store_id",
    );
    const heading = within(dialog).getByRole("heading", { level: 3, name: "May use this column" });
    expect(within(dialog).getByText(/Lakana does not read their SQL/)).toBeVisible();
    const may = within(dialog).getByRole("region", { name: "What may use it" });
    expect(
      within(may).getByRole("link", { name: "gold.sales.fact_sales/store_open" }),
    ).toHaveAttribute("href", "/catalog/prod/gold.sales/fact_sales/health");
    // The sure ones come first, then the group that only may use it.
    expect(sure.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(heading.compareDocumentPosition(may) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("says when nothing declared uses the column", async () => {
    const dialog = await dialogWith({ nodes: [START], edges: [], next_cursor: null });

    expect(
      await within(dialog).findByText("Nothing declared depends on this column."),
    ).toBeVisible();
    expect(within(dialog).queryByRole("region")).toBeNull();
  });

  it("says why the read failed and reads again", async () => {
    let failing = true;
    renderShell(PAGE, {
      routes: {
        ...ROUTES,
        [`GET ${IMPACT_PATH}`]: () =>
          failing
            ? { status: 503, body: { detail: "The walk ran past its time. Try again shortly." } }
            : { status: 200, body: { nodes: [START], edges: [], next_cursor: null } },
      },
    });
    const dialog = await screen.findByRole("dialog", { name: "What uses store_id" });

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "The walk ran past its time. Try again shortly.",
    );
    failing = false;
    within(dialog).getByRole("button", { name: "Try again" }).click();

    await waitFor(() => {
      expect(within(dialog).getByText("Nothing declared depends on this column.")).toBeVisible();
    });
  });

  it("puts the focus on its title when Show more brings no row and no more", async () => {
    const { user } = renderShell(PAGE, {
      routes: {
        ...ROUTES,
        [`GET ${IMPACT_PATH}`]: (request) => ({
          status: 200,
          body: request.path.includes("cursor=")
            ? { nodes: [], edges: [], next_cursor: null }
            : {
                nodes: [
                  START,
                  impactNode(graphNode("term", "store", 1), "links", "gold.sales.fact_sales"),
                ],
                edges: [],
                next_cursor: "c2",
              },
        }),
      },
    });
    const dialog = await screen.findByRole("dialog", { name: "What uses store_id" });

    await user.click(await within(dialog).findByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(within(dialog).queryByRole("button", { name: "Show more" })).toBeNull();
    });
    await waitFor(() => {
      expect(within(dialog).getByRole("heading", { name: "What uses store_id" })).toHaveFocus();
    });
  });
});
