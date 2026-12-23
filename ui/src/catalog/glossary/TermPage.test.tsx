import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { aRelatedTerm, aTerm, aTermLink } from "../../test/glossary";
import { renderShell } from "../../test/render";
import type { FakeAnswer } from "../../test/server";

const ADDRESS = "/catalog/glossary/net_revenue?env=prod";
const TERM = "GET /api/v1/environments/prod/terms/net_revenue";

const NET = aTerm({ key: "net_revenue" });

/**
 * An answer with one term.
 *
 * @param term - The term.
 * @returns The answer.
 */
function found(term = NET): FakeAnswer {
  return { status: 200, body: term };
}

/**
 * The "Where it is used" panel's rows below the head.
 *
 * @returns The rows.
 */
function useRows(): HTMLElement[] {
  return within(screen.getByRole("region", { name: "Where it is used" }))
    .getAllByRole("row")
    .slice(1);
}

describe("TermPage", () => {
  it("shows the name, key, definition, synonyms, owner and repository", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            synonyms: ["Net sales", "Turnover"],
            definition: "Sales after returns.\nBefore tax.",
          }),
        ),
      },
    });

    expect(await screen.findByRole("heading", { level: 1, name: "Net revenue" })).toBeVisible();
    expect(screen.getByText("net_revenue", { selector: ".term-key" })).toBeInTheDocument();
    const panel = screen.getByRole("heading", { name: "Definition" }).closest(".flat-panel");
    expect(panel).not.toBeNull();
    const scope = within(panel as HTMLElement);
    expect(scope.getByText(/Sales after returns\./)).toHaveClass("term-definition");
    expect(scope.getByText("Net sales, Turnover")).toBeInTheDocument();
    expect(scope.getByText("finance")).toBeInTheDocument();
    expect(scope.getByText("sales-project")).toBeInTheDocument();
    expect(scope.getByText("Related terms").parentElement).toHaveClass("fact-list");
    await waitFor(() => {
      expect(document.title).toBe("Net revenue · Lakana");
    });
  });

  it("says None for a term without synonyms", async () => {
    renderShell(ADDRESS, {
      routes: { [TERM]: found(aTerm({ key: "net_revenue", synonyms: [] })) },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    expect(screen.getByText("Synonyms").nextElementSibling).toHaveTextContent("None");
    expect(screen.getByText("Related terms").nextElementSibling).toHaveTextContent("None");
    expect(screen.getByText("Named as related by").nextElementSibling).toHaveTextContent("None");
  });

  it("links each table and column to its place, the column to the Columns tab", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            links: [
              aTermLink({ table: "gold.sales.fact_sales", column: null, kind: "table" }),
              aTermLink({ table: "gold.sales.fact_sales", column: "net_amount" }),
            ],
          }),
        ),
      },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    const [tableRow, columnRow] = useRows();
    const tableLink = within(tableRow as HTMLElement).getByRole("link", {
      name: "gold.sales.fact_sales",
    });
    expect(tableLink).toHaveAttribute("href", "/catalog/prod/gold.sales/fact_sales");
    expect(tableLink).toHaveClass("row-name");
    expect(tableRow).toHaveTextContent("Table");
    expect(tableRow?.querySelector(".second")).toBeNull();
    const columnLink = within(columnRow as HTMLElement).getByRole("link", {
      name: "gold.sales.fact_sales",
    });
    expect(columnLink).toHaveAttribute("href", "/catalog/prod/gold.sales/fact_sales/columns");
    expect(columnRow?.querySelector(".second")).toHaveTextContent("net_amount");
    expect(columnRow).toHaveTextContent("Column");
    expect(within(columnRow as HTMLElement).getByText("›")).toBeInTheDocument();
  });

  it("opens a measure on the Columns tab", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            links: [aTermLink({ column: "total_net", kind: "measure" })],
          }),
        ),
      },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    const [row] = useRows();
    expect(within(row as HTMLElement).getByRole("link")).toHaveAttribute(
      "href",
      "/catalog/prod/gold.sales/fact_sales/columns",
    );
    expect(row).toHaveTextContent("Measure");
    expect(row?.querySelector(".second")).toHaveTextContent("total_net");
  });

  it("opens the link of a row by a click on its text", async () => {
    const { router, user } = renderShell(ADDRESS, {
      routes: { [TERM]: found(aTerm({ key: "net_revenue", links: [aTermLink()] })) },
    });
    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    await user.click(within(useRows()[0] as HTMLElement).getByText("Column"));

    expect(router.state.location.pathname).toBe("/catalog/prod/gold.sales/fact_sales/columns");
  });

  it("says in words that a linked table or column is gone, without a link", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            links: [
              aTermLink({ table: "gold.old.sales", column: null, kind: "table", missing: true }),
              aTermLink({ table: "gold.sales.fact_sales", column: "gone", missing: true }),
            ],
          }),
        ),
      },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    const [tableRow, columnRow] = useRows();
    expect(within(tableRow as HTMLElement).queryByRole("link")).not.toBeInTheDocument();
    expect(tableRow).toHaveTextContent("gold.old.sales");
    expect(tableRow).toHaveTextContent("This table is not in prod");
    expect(tableRow?.querySelector("span.row-name")).not.toBeNull();
    expect(within(tableRow as HTMLElement).queryByText("›")).not.toBeInTheDocument();
    expect(within(columnRow as HTMLElement).queryByRole("link")).not.toBeInTheDocument();
    expect(columnRow).toHaveTextContent("gold.sales.fact_sales");
    expect(columnRow).toHaveTextContent("No longer in prod");
    expect(columnRow?.querySelector(".second")).toHaveTextContent("gone");
    expect(within(columnRow as HTMLElement).queryByText("›")).not.toBeInTheDocument();
  });

  it("shows a dotted name that cannot be split as text", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            links: [aTermLink({ table: "nodot", column: null, kind: "table" })],
          }),
        ),
      },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    const [row] = useRows();
    expect(within(row as HTMLElement).queryByRole("link")).not.toBeInTheDocument();
    expect(row).toHaveTextContent("nodot");
  });

  it("links related terms, and names a missing one as text", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            related: [
              aRelatedTerm(),
              aRelatedTerm({ key: "churn rate", name: null, missing: true }),
            ],
          }),
        ),
      },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    const facts = screen.getByText("Related terms").nextElementSibling as HTMLElement;
    expect(within(facts).getByRole("link", { name: "Gross revenue" })).toHaveAttribute(
      "href",
      "/catalog/glossary/gross-revenue?env=prod",
    );
    expect(within(facts).queryByRole("link", { name: /churn/ })).not.toBeInTheDocument();
    expect(facts).toHaveTextContent("churn rate");
    expect(facts).toHaveTextContent("not in this glossary");
  });

  it("names a related term by its key when the server sent no name", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            related: [aRelatedTerm({ key: "gross-revenue", name: null })],
          }),
        ),
      },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    expect(screen.getByRole("link", { name: "gross-revenue" })).toHaveAttribute(
      "href",
      "/catalog/glossary/gross-revenue?env=prod",
    );
  });

  it("links the terms that name it", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(aTerm({ key: "net_revenue", related_by: ["gross-revenue", "margin"] })),
      },
    });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    const facts = screen.getByText("Named as related by").nextElementSibling as HTMLElement;
    expect(within(facts).getByRole("link", { name: "gross-revenue" })).toHaveAttribute(
      "href",
      "/catalog/glossary/gross-revenue?env=prod",
    );
    expect(within(facts).getByRole("link", { name: "margin" })).toHaveAttribute(
      "href",
      "/catalog/glossary/margin?env=prod",
    );
  });

  it("says so when no table the person may see uses it", async () => {
    renderShell(ADDRESS, { routes: { [TERM]: found() } });

    expect(
      await screen.findByText("No table or column you may see uses this term."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Where it is used" })).toBeInTheDocument();
  });

  it("says so for a term the environment does not have, with the way back", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: { status: 404, body: { code: "not_found", detail: "No such term." } },
      },
    });

    expect(await screen.findByText("No term net_revenue in prod.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the glossary" })).toHaveAttribute(
      "href",
      "/catalog?env=prod&view=glossary",
    );
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("shows the server's sentence for a key it refuses", async () => {
    const refusal = "The term key may not hold control characters.";
    renderShell(ADDRESS, {
      routes: { [TERM]: { status: 422, body: { code: "invalid", detail: refusal } } },
    });

    const alert = await screen.findByRole("alert");

    expect(alert).toHaveTextContent(refusal);
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("shows the error state with Try again", async () => {
    let answered = 0;
    const { user } = renderShell(ADDRESS, {
      routes: {
        [TERM]: () => {
          answered += 1;
          return answered === 1
            ? {
                status: 503,
                body: { code: "service_unavailable", detail: "Try again in a moment." },
              }
            : found();
        },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a moment.");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Net revenue" })).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows Not found without an environment in the address", async () => {
    const { server } = renderShell("/catalog/glossary/net_revenue", {
      routes: { [TERM]: found() },
    });

    expect(
      await screen.findByRole("heading", { level: 1, name: "This page does not exist" }),
    ).toBeVisible();
    expect(server.sent.some((request) => request.path.includes("/terms/"))).toBe(false);
  });

  it("leads back to the glossary of its environment", async () => {
    const { router, user } = renderShell(ADDRESS, { routes: { [TERM]: found() } });
    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    const trail = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(trail).getByRole("link", { name: "Catalog" })).toHaveAttribute(
      "href",
      "/catalog",
    );
    await user.click(within(trail).getByRole("link", { name: "Glossary of prod" }));

    expect(router.state.location.pathname).toBe("/catalog");
    expect(router.state.location.search).toBe("?env=prod&view=glossary");
  });

  it("marks hidden characters in the name, definition and a synonym", async () => {
    renderShell(ADDRESS, {
      routes: {
        [TERM]: found(
          aTerm({
            key: "net_revenue",
            name: "Net‮revenue",
            definition: "Sales​after returns.",
            synonyms: ["Net‮sales"],
          }),
        ),
      },
    });

    const heading = await screen.findByRole("heading", { level: 1, name: /NetU/ });

    expect(heading).toHaveTextContent("NetU+202Erevenue");
    expect(document.querySelector(".term-definition")).toHaveTextContent(
      "SalesU+200Bafter returns.",
    );
    expect(screen.getByText("Synonyms").nextElementSibling).toHaveTextContent("NetU+202Esales");
    expect(document.body.textContent).not.toContain("‮");
  });

  it("reads the term once", async () => {
    const { server } = renderShell(ADDRESS, { routes: { [TERM]: found() }, strict: true });

    await screen.findByRole("heading", { level: 1, name: "Net revenue" });

    await waitFor(() => {
      expect(server.sent.filter((request) => request.path.includes("/terms/"))).toHaveLength(1);
    });
  });
});
