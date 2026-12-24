import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router";
import { describe, expect, it } from "vitest";

import type { SearchHitOut, SearchKindOut } from "../api/search";
import { aColumnHit, aPersonHit, aTableHit } from "../test/search";
import { type FakeAnswer, fakeServer, type FakeServer } from "../test/server";

/** A request the fake server saw. */
type SentRequest = FakeServer["sent"][number];
import { SearchSection } from "./SearchSection";

const SEARCH = "GET /api/v1/environments/prod/search";

/**
 * A table hit with its own name.
 *
 * @param index - Its number.
 * @returns The hit.
 */
function numbered(index: number): SearchHitOut {
  return aTableHit({ name: `gold.table_${String(index)}`, table: `table_${String(index)}` });
}

/**
 * The hits numbered from `from`, `count` of them.
 *
 * @param from - The first number.
 * @param count - How many.
 * @returns The hits.
 */
function hits(from: number, count: number): SearchHitOut[] {
  return Array.from({ length: count }, (_unused, index) => numbered(from + index));
}

/**
 * A group of table hits.
 *
 * @param over - What differs.
 * @returns The group.
 */
function group(over: Partial<SearchKindOut> = {}): SearchKindOut {
  return { kind: "table", searched: true, count: 12, capped: false, results: hits(0, 5), ...over };
}

/**
 * Shows where the router is.
 *
 * @returns The address.
 */
function Where(): React.JSX.Element {
  const location = useLocation();
  return <output data-testid="where">{location.pathname + location.search}</output>;
}

/**
 * Renders a section in a router, with a server that answers the pages.
 *
 * @param shown - The group.
 * @param pages - What the later pages answer, in order.
 * @returns The fake server's requests.
 */
function renderSection(
  shown: SearchKindOut,
  pages: readonly (FakeAnswer | Promise<FakeAnswer>)[] = [],
): { sent: SentRequest[]; user: ReturnType<typeof userEvent.setup> } {
  let next = 0;
  const server = fakeServer({
    [SEARCH]: () => {
      const answer = pages[next] ?? { status: 404, body: { detail: "no page" } };
      next += 1;
      return answer;
    },
  });
  const router = createMemoryRouter([
    {
      path: "*",
      element: (
        <>
          <SearchSection environment="prod" q="rank" group={shown} reload={() => undefined} />
          <Where />
        </>
      ),
    },
  ]);
  const user = userEvent.setup();
  render(<RouterProvider router={router} />);
  return { sent: server.sent, user };
}

/**
 * A page answer.
 *
 * @param results - The hits.
 * @param more - Whether more follow.
 * @returns The answer.
 */
function page(results: SearchHitOut[], more: boolean): FakeAnswer {
  return { status: 200, body: results, ...(more ? { next: "c1" } : {}) };
}

/**
 * The rows of the table.
 *
 * @returns The body rows.
 */
function rows(): HTMLElement[] {
  return within(screen.getByRole("table")).getAllByRole("row").slice(1);
}

describe("SearchSection", () => {
  it("heads the section with the kind and its count", () => {
    renderSection(group());

    expect(screen.getByRole("heading", { level: 2, name: "Tables · 12" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Tables · 12" })).toHaveClass("flat-panel");
    expect(rows()).toHaveLength(5);
  });

  it("writes 100+ when the count is capped", () => {
    renderSection(group({ count: 100, capped: true }));

    expect(screen.getByRole("heading", { level: 2, name: "Tables · 100+" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show all 100+" })).toBeInTheDocument();
  });

  it("opens each row's object", async () => {
    const { user } = renderSection(
      group({
        kind: "column",
        count: 2,
        results: [aColumnHit(), aColumnHit({ column: null, name: "gold.x.y" })],
      }),
    );

    const link = screen.getByRole("link", { name: "station_id" });
    expect(link).toHaveAttribute(
      "href",
      "/catalog/prod/gold/station_ranking/columns?column=station_id",
    );
    expect(screen.getAllByText("›")).toHaveLength(2);
    // A hit whose object has no page is text, with no link over its row.
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getByText("gold.x.y")).toHaveClass("row-name");

    await user.click(within(rows()[0] as HTMLElement).getByText("gold.station_ranking"));

    expect(screen.getByTestId("where")).toHaveTextContent(
      /^\/catalog\/prod\/gold\/station_ranking/,
    );
  });

  it("opens a person and leaves a plain row alone on click", async () => {
    const { user } = renderSection(
      group({
        kind: "principal",
        count: 2,
        results: [aPersonHit(), aPersonHit({ principal: null, name: "gone" })],
      }),
    );

    await user.click(within(rows()[1] as HTMLElement).getByText("gone"));
    expect(screen.getByTestId("where")).toHaveTextContent("/");
    await user.click(within(rows()[0] as HTMLElement).getByText("Person"));

    expect(screen.getByTestId("where")).toHaveTextContent("/settings/access/people/ada.berg");
  });

  it("shows all in place, the first hits once, then more, with the focus on the first new row", async () => {
    const { sent, user } = renderSection(group({ count: 100, capped: true }), [
      page(hits(0, 20), true),
      page(hits(20, 3), false),
    ]);

    const button = screen.getByRole("button", { name: "Show all 100+" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    await user.click(button);

    await waitFor(() => {
      expect(rows()).toHaveLength(20);
    });
    expect(sent.at(-1)?.path).toBe("/api/v1/environments/prod/search?q=rank&kind=table&limit=25");
    expect(rows()[5]).toHaveFocus();
    expect(screen.getByRole("button", { name: "Show fewer" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );

    await user.click(screen.getByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(rows()).toHaveLength(23);
    });
    expect(sent.at(-1)?.path).toContain("limit=20&cursor=c1");
    expect(rows()[20]).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("shows fewer without reading again", async () => {
    const { sent, user } = renderSection(group(), [page(hits(0, 12), false)]);
    await user.click(screen.getByRole("button", { name: "Show all 12" }));
    await waitFor(() => {
      expect(rows()).toHaveLength(12);
    });
    const reads = sent.length;

    await user.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(rows()).toHaveLength(5);
    await user.click(screen.getByRole("button", { name: "Show all 12" }));

    expect(rows()).toHaveLength(12);
    expect(rows()[5]).toHaveFocus();
    expect(sent).toHaveLength(reads);
  });

  it("offers more after fewer when the later pages are not all read", async () => {
    const { user } = renderSection(group({ count: 100, capped: true }), [page(hits(0, 20), true)]);
    await user.click(screen.getByRole("button", { name: "Show all 100+" }));
    await waitFor(() => {
      expect(rows()).toHaveLength(20);
    });

    await user.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show all 100+" }));

    expect(rows()).toHaveLength(20);
    expect(screen.getByRole("button", { name: "Show more" })).toBeInTheDocument();
  });

  it("offers no Show all when every hit is shown", () => {
    renderSection(group({ count: 5 }));

    expect(screen.queryByRole("button")).toBeNull();
  });

  it("keeps the first rows when a later page fails, with Try again", async () => {
    const { user } = renderSection(group(), [
      { status: 503, body: { detail: "down" } },
      page(hits(0, 12), false),
    ]);

    await user.click(screen.getByRole("button", { name: "Show all 12" }));

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(rows()).toHaveLength(5);
    expect(screen.getByRole("button", { name: "Show fewer" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => {
      expect(rows()).toHaveLength(12);
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("hides the error of a failed later page after Show fewer", async () => {
    const { user } = renderSection(group(), [
      { status: 503, body: { detail: "down" } },
      page(hits(0, 12), false),
    ]);
    await user.click(screen.getByRole("button", { name: "Show all 12" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Show fewer" }));

    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("reads the first later page once when Show all is pressed again while it is on its way", async () => {
    let release: (answer: FakeAnswer) => void = () => undefined;
    const slow = new Promise<FakeAnswer>((resolve) => {
      release = resolve;
    });
    const { sent, user } = renderSection(group(), [slow]);

    await user.click(screen.getByRole("button", { name: "Show all 12" }));
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show fewer" }));
    await user.click(screen.getByRole("button", { name: "Show all 12" }));
    await act(async () => {
      release(page(hits(0, 12), false));
      await slow;
    });

    await waitFor(() => {
      expect(rows()).toHaveLength(12);
    });
    expect(sent.filter((request) => request.path.includes("/search?"))).toHaveLength(1);
    expect(new Set(rows().map((row) => row.textContent)).size).toBe(12);
  });
});
