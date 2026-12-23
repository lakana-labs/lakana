import { act, screen, waitFor, within } from "@testing-library/react";
import i18next from "i18next";
import { describe, expect, it } from "vitest";

import { aRelatedTerm, aTerm, aTermLink } from "../../test/glossary";
import { textLanguageSaved } from "../../shell/textLanguage";
import { renderShell } from "../../test/render";
import type { FakeAnswer } from "../../test/server";

const ADDRESS = "/catalog?env=prod&view=glossary";
const TERMS = "GET /api/v1/environments/prod/terms";

// What a term links to and relates to is for its own page; the list shows none of it.
const NET = aTerm({
  links: [aTermLink(), aTermLink({ column: null, kind: "table", missing: true })],
  related: [aRelatedTerm()],
});
const GROSS = aTerm({
  key: "gross-revenue",
  id: "7d1e9b52-0c3a-4f68-8b24-6a9d3e5c1f70",
  name: "Gross revenue",
  definition: "Sales before returns, discounts and tax.",
  synonyms: [],
  owner: "sales-ops",
});

/**
 * An answer with a page of terms.
 *
 * @param items - The terms.
 * @param nextCursor - The cursor of the next page.
 * @returns The answer.
 */
function page(items = [NET, GROSS], nextCursor: string | null = null): FakeAnswer {
  return { status: 200, body: { items, next_cursor: nextCursor } };
}

/**
 * The list's rows below the head.
 *
 * @returns The rows.
 */
function rows(): HTMLElement[] {
  return within(screen.getByRole("region", { name: "Glossary terms" }))
    .getAllByRole("row")
    .slice(1);
}

describe("GlossaryView", () => {
  it("lists each term with its key, definition and owner, each opening its page", async () => {
    const { server, router, user } = renderShell(ADDRESS, { routes: { [TERMS]: page() } });

    const link = await screen.findByRole("link", { name: "Net revenue" });

    expect(link).toHaveAttribute("href", "/catalog/glossary/net-revenue?env=prod");
    expect(link).toHaveClass("row-name");
    const [first, second] = rows();
    expect(first).toHaveTextContent("net-revenue");
    expect(first).toHaveTextContent("Sales after returns and discounts, before tax.");
    expect(first).toHaveTextContent("finance");
    expect(first?.querySelector(".second")).toHaveTextContent("net-revenue");
    expect(first?.querySelector(".glossary-definition")).toHaveTextContent(
      "Sales after returns and discounts, before tax.",
    );
    expect(second).toHaveTextContent("sales-ops");
    expect(screen.getAllByText("›")).toHaveLength(2);
    expect(
      screen.getByText(/The business terms of prod: what each means and which tables/),
    ).toHaveClass("page-purpose");
    expect(server.sent.map((request) => request.path)).toContain(
      "/api/v1/environments/prod/terms?limit=100",
    );

    await user.click(within(second as HTMLElement).getByText("sales-ops"));

    expect(router.state.location.pathname).toBe("/catalog/glossary/gross-revenue");
    expect(router.state.location.search).toBe("?env=prod");
  });

  it("keeps the terms with a quiet note when they cannot be read in a newly saved language", async () => {
    const { server } = renderShell("/catalog?env=prod&view=glossary", {
      routes: { [TERMS]: page() },
    });
    await screen.findByRole("link", { name: NET.name });
    server.route({ [TERMS]: { status: 502, body: { detail: "Bad Gateway" } } });

    act(() => {
      textLanguageSaved();
    });

    expect(
      await screen.findByText(
        "Some texts are still in the language shown before: they could not be read again. Reload the page to try again.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("link", { name: NET.name })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("asks for an environment first", async () => {
    const { server } = renderShell("/catalog?view=glossary", { routes: { [TERMS]: page() } });

    expect(await screen.findByText(/are listed per environment/)).toBeInTheDocument();

    expect(screen.getByRole("link", { name: "prod" })).toHaveAttribute(
      "href",
      "/catalog?env=prod&view=glossary",
    );
    expect(server.sent.some((request) => request.path.includes("/terms"))).toBe(false);
  });

  it("ignores the namespace and says the glossary is the whole environment's", async () => {
    const { server } = renderShell("/catalog?env=prod&ns=gold&view=glossary", {
      routes: { [TERMS]: page() },
    });

    await screen.findByRole("link", { name: "Net revenue" });

    expect(server.sent.filter((request) => request.path.includes("/terms"))).toHaveLength(1);
    expect(server.sent.at(-1)?.path ?? "").not.toContain("gold");
  });

  it("filters by the text typed in the field", async () => {
    const { server, router, user } = renderShell(ADDRESS, {
      routes: {
        [TERMS]: (request) =>
          request.path.includes("q=revenue") ? page([NET]) : page([NET, GROSS]),
      },
    });
    await screen.findByRole("link", { name: "Gross revenue" });

    await user.type(screen.getByRole("searchbox", { name: "Search the glossary" }), "revenue");

    await waitFor(() => {
      expect(server.sent.some((request) => request.path.includes("q=revenue"))).toBe(true);
    });
    expect(router.state.location.search).toBe("?env=prod&view=glossary&q=revenue");
    await waitFor(() => {
      expect(screen.queryByRole("link", { name: "Gross revenue" })).not.toBeInTheDocument();
    });
    expect(screen.getByRole("link", { name: "Net revenue" })).toBeInTheDocument();
  });

  it("keeps the text when switching from All", async () => {
    const { server, router, user } = renderShell("/catalog?env=prod&q=revenue", {
      routes: { [TERMS]: page([NET]) },
    });
    await screen.findByRole("link", { name: "fact_sales" });

    await user.click(screen.getByRole("link", { name: "Glossary" }));

    expect(router.state.location.search).toBe("?env=prod&view=glossary&q=revenue");
    await screen.findByRole("link", { name: "Net revenue" });
    expect(screen.getByRole("searchbox", { name: "Search the glossary" })).toHaveValue("revenue");
    expect(server.sent.some((request) => request.path.includes("/terms?q=revenue"))).toBe(true);
  });

  it("says so when the environment has no terms the person may see", async () => {
    renderShell(ADDRESS, { routes: { [TERMS]: page([]) } });

    expect(
      await screen.findByText("No glossary terms in prod that you may see."),
    ).toBeInTheDocument();
    const how = screen.getByRole("link", { name: /Keep a glossary/ });
    expect(how).toHaveAttribute(
      "href",
      "https://lakana-labs.github.io/lakana/how-to/keep-a-glossary/",
    );
    expect(screen.getByText(/YAML files under glossary\//)).toBeInTheDocument();
  });

  it("says what was searched when nothing matches", async () => {
    renderShell(`${ADDRESS}&q=churn`, { routes: { [TERMS]: page([]) } });

    expect(await screen.findByText("No term in prod matches “churn”.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Keep a glossary/ })).not.toBeInTheDocument();
  });

  it("shows the server's refusal of a text, not the error state", async () => {
    const refusal = "The search text may not hold control characters.";
    const { server } = renderShell(`${ADDRESS}&q=a%09b`, {
      routes: {
        [TERMS]: { status: 422, body: { code: "invalid", detail: refusal } },
      },
    });

    await waitFor(() => {
      expect(server.sent.some((request) => request.path.includes("/terms"))).toBe(true);
    });
    const alert = await screen.findByRole("alert");

    expect(alert).toHaveTextContent(refusal);
    expect(alert).toHaveClass("step-error");
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search the glossary" })).toBeInTheDocument();
  });

  it("says the environment does not exist any more, with the way back", async () => {
    const { server } = renderShell(ADDRESS, {
      routes: {
        [TERMS]: {
          status: 404,
          body: { code: "not_found", detail: "Environment `prod` does not exist." },
        },
      },
    });

    await waitFor(() => {
      expect(server.sent.some((request) => request.path.includes("/terms"))).toBe(true);
    });

    expect(await screen.findByText("prod does not exist any more.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Show all tables" })).toHaveAttribute(
      "href",
      "/catalog",
    );
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("shows the error state with Try again when the server cannot be reached", async () => {
    let answered = 0;
    const { user } = renderShell(ADDRESS, {
      routes: {
        [TERMS]: () => {
          answered += 1;
          return answered === 1
            ? {
                status: 503,
                body: { code: "service_unavailable", detail: "Try again in a moment." },
              }
            : page([NET]);
        },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a moment.");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("link", { name: "Net revenue" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("reads the next page with Show more", async () => {
    const { server, user } = renderShell(ADDRESS, {
      routes: {
        [TERMS]: (request) =>
          request.path.includes("cursor=c1") ? page([GROSS]) : page([NET], "c1"),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    expect(server.sent.at(-1)?.path).toContain("cursor=c1");
    expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
  });

  it("sends the same text with each cursor", async () => {
    const { server, user } = renderShell(`${ADDRESS}&q=rev`, {
      routes: {
        [TERMS]: (request) =>
          request.path.includes("cursor=c1") ? page([GROSS]) : page([NET], "c1"),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    expect(server.sent.at(-1)?.path).toContain("q=rev");
    expect(server.sent.at(-1)?.path).toContain("cursor=c1");
  });

  it("marks a term name with a hidden character", async () => {
    renderShell(ADDRESS, {
      routes: { [TERMS]: page([aTerm({ name: "Net‮revenue", owner: "fin​ance" })]) },
    });

    const link = await screen.findByRole("link", { name: /Net/ });

    expect(link).toHaveTextContent("NetU+202Erevenue");
    expect(screen.getAllByText("U+202E")[0]).toHaveClass("char-mark");
    expect(screen.getByText("U+200B")).toHaveClass("char-mark");
  });

  it("does not read again when the interface language changes", async () => {
    const { server } = renderShell(ADDRESS, { routes: { [TERMS]: page() } });
    await screen.findByRole("link", { name: "Net revenue" });
    const reads = (): number =>
      server.sent.filter((request) => request.path.includes("/terms")).length;
    expect(reads()).toBe(1);

    try {
      await act(async () => {
        await i18next.changeLanguage("en-GB");
      });
    } finally {
      await act(async () => {
        await i18next.changeLanguage("en");
      });
    }

    expect(screen.getByRole("link", { name: "Net revenue" })).toBeInTheDocument();
    expect(reads()).toBe(1);
  });
});
