import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GraphOut } from "../../api";
import { expectPending, held } from "../../test/pending";
import { renderShell } from "../../test/render";
import type { FakeServer } from "../../test/server";
import {
  assetNode,
  DOWN,
  graphEdge,
  graphNode,
  LINEAGE_PATH,
  lineage,
  ROOT,
  RUN_LINEAGE,
  table,
  TABLE,
  TABLE_PATH,
  UP,
  UP2,
  WRITING_RUN,
} from "../../test/table";

/** How often the tab laid out its drawing. */
const counted = vi.hoisted(() => ({ layouts: 0 }));

/** Every read of the table's run lineage the tab started, to await their settling. */
const runReads = vi.hoisted(() => ({ sent: [] as Promise<unknown>[] }));

vi.mock("../../api/history", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/history")>();
  return {
    ...actual,
    getRunLineage: (...args: Parameters<typeof actual.getRunLineage>) => {
      const read = actual.getRunLineage(...args);
      runReads.sent.push(read);
      return read;
    },
  };
});

vi.mock("./layout", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./layout")>();
  return {
    ...actual,
    layout: (...args: Parameters<typeof actual.layout>) => {
      counted.layouts += 1;
      return actual.layout(...args);
    },
  };
});

/**
 * An upstream answer of 400 nodes and 650 edges, about what the server's 500-node page allows:
 * 150 assets, each building the table before it and reading the next (and the first 50 one
 * more), 150 tables, 50 jobs running three assets each and 50 connections used by three each.
 *
 * @returns The answer.
 */
function largeUpstream(): GraphOut {
  const tables = [
    ROOT,
    ...Array.from({ length: 150 }, (_, at) =>
      graphNode("table", `staging.t${String(at + 1)}`, at + 1),
    ),
  ];
  const assets = Array.from({ length: 150 }, (_, at) =>
    assetNode(`staging.a${String(at)}`, at + 1),
  );
  const jobs = Array.from({ length: 50 }, (_, at) =>
    graphNode("job", `analytics/job${String(at)}`, 1),
  );
  const connections = Array.from({ length: 50 }, (_, at) =>
    graphNode("connection", `pg-${String(at)}`, 1, { connection_kind: "postgresql" }),
  );
  const edges = assets.flatMap((asset, at) => [
    graphEdge("builds", asset, tables[at] as GraphOut["nodes"][number]),
    graphEdge("reads", asset, tables[at + 1] as GraphOut["nodes"][number]),
    ...(at < 50 ? [graphEdge("reads", asset, tables[at + 2] as GraphOut["nodes"][number])] : []),
    graphEdge("runs", jobs[Math.floor(at / 3)] as GraphOut["nodes"][number], asset),
    graphEdge("uses", asset, connections[Math.floor(at / 3)] as GraphOut["nodes"][number]),
  ]);
  return lineage([...tables.slice(1), ...assets, ...jobs, ...connections], edges);
}

/** The large answer, built once. */
const LARGE = largeUpstream();

const PAGE = "/catalog/prod/gold.sales/fact_sales";
const TAB = `${PAGE}/lineage`;
const ROUTE = `GET ${LINEAGE_PATH}`;

/**
 * A lineage route that answers each way and depth with its own answer.
 *
 * @param answers - The answer by `upstream` or `downstream` and the depth, such as `up2`; the depth-1
 *   answers {@link UP} and {@link DOWN} otherwise.
 * @returns The route.
 */
function answering(
  answers: Readonly<Record<string, GraphOut>>,
): (request: { readonly path: string }) => { status: number; body: GraphOut } {
  return (request) => {
    const query = new URLSearchParams(request.path.split("?")[1]);
    const way = query.get("direction") as string;
    const fallback = way === "upstream" ? UP : DOWN;
    return { status: 200, body: answers[`${way}${query.get("depth") as string}`] ?? fallback };
  };
}

/**
 * The depths of the lineage the tab asked for, one way.
 *
 * @param server - The fake server.
 * @param way - `upstream` or `downstream`.
 * @returns The depths, in order.
 */
function depths(server: FakeServer, way: "upstream" | "downstream"): string[] {
  return server.sent
    .filter((request) => request.path.startsWith(LINEAGE_PATH))
    .map((request) => new URLSearchParams(request.path.split("?")[1]))
    .filter((query) => query.get("direction") === way)
    .map((query) => query.get("depth") as string);
}

/**
 * The drawing's region, once the lineage arrived.
 *
 * @returns The region.
 */
function region(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "Lineage of fact_sales" });
}

/**
 * The link of a table's box in the drawing.
 *
 * @param path - The table page the link opens.
 * @returns The link.
 */
async function boxLink(path: string): Promise<Element> {
  const drawing = await region();
  const link = drawing.querySelector(`a[href="${path}"]`);
  expect(link).not.toBeNull();
  return link as Element;
}

describe("LineageTab", () => {
  it("opens one step each way from the table's id", async () => {
    const { server } = renderShell(TAB);

    await region();

    const node = `node=table%3A${TABLE.uuid}`;
    const paths = server.sent.map((request) => request.path);
    expect(paths).toContain(`${LINEAGE_PATH}?${node}&direction=upstream&depth=1&limit=500`);
    expect(paths).toContain(`${LINEAGE_PATH}?${node}&direction=downstream&depth=1&limit=500`);
  });

  it("draws the lineage in a focusable region beside its text alternative", async () => {
    renderShell(TAB);

    const drawing = await region();

    expect(drawing).toHaveAttribute("tabindex", "0");
    expect(drawing.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByRole("list", { name: "Lineage as a list" })).toBeVisible();
    expect(screen.getByRole("heading", { level: 2, name: "As a list" })).toBeVisible();
  });

  it("says it reads the lineage until both ways arrived", async () => {
    const slow = held();
    renderShell(TAB, { routes: { [ROUTE]: slow.route } });

    expect(await screen.findByText("Reading the lineage…")).toHaveAttribute("role", "status");

    await act(async () => {
      slow.release({ status: 200, body: UP });
      await Promise.resolve();
    });
    expect(await region()).toBeVisible();
  });

  it("expands one step up and keeps it in the address", async () => {
    const { user, router, server } = renderShell(TAB, {
      routes: { [ROUTE]: answering({ upstream2: UP2 }) },
    });
    await region();

    await user.click(screen.getByRole("button", { name: "Show more upstream" }));

    expect(router.state.location.search).toBe("?upstream=2");
    expect(await boxLink("/catalog/prod/bronze/sales_raw")).toBeTruthy();
    // Something is two steps up, so there may be more.
    expect(screen.getByRole("button", { name: "Show more upstream" })).toHaveFocus();
    expect(depths(server, "upstream")).toEqual(["1", "2"]);

    await act(async () => {
      await router.navigate(-1);
    });

    expect(router.state.location.search).toBe("");
    await waitFor(() => {
      expect(depths(server, "upstream")).toEqual(["1", "2", "1"]);
    });
    await waitFor(async () => {
      expect((await region()).querySelector('a[href="/catalog/prod/bronze/sales_raw"]')).toBeNull();
    });
  });

  it("opens an address with the old names at the same depths and writes the new ones", async () => {
    const { user, router, server } = renderShell(`${TAB}?up=2`, {
      routes: { [ROUTE]: answering({ upstream2: UP2 }) },
    });
    await region();
    expect(depths(server, "upstream")).toEqual(["2"]);

    await user.click(screen.getByRole("button", { name: "Show more upstream" }));

    expect(router.state.location.search).toBe("?upstream=3");
  });

  it("says under the drawing how far it reaches each way", async () => {
    const { user } = renderShell(TAB, {
      routes: { [ROUTE]: answering({ upstream2: UP2 }) },
    });
    const drawing = await region();
    const reach = await screen.findByText("Showing 1 step upstream and 1 downstream.");
    expect(drawing.compareDocumentPosition(reach) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Show more upstream" }));

    expect(await screen.findByText("Showing 2 steps upstream and 1 downstream.")).toBeVisible();
  });

  it("says how far the drawing reaches, not how far the address asked", async () => {
    renderShell(`${TAB}?upstream=10`, { routes: { [ROUTE]: answering({}) } });
    await region();

    expect(await screen.findByText("Showing 1 step upstream and 1 downstream.")).toBeVisible();
  });

  it("waits on the pressed button while the next step is read", async () => {
    const slow = held();
    const { user } = renderShell(TAB, {
      routes: {
        [ROUTE]: (request) =>
          request.path.includes("direction=downstream&depth=2")
            ? slow.route()
            : answering({})(request),
      },
    });
    await region();

    await user.click(screen.getByRole("button", { name: "Show more downstream" }));

    expectPending(screen.getByRole("button", { name: /Show more downstream/ }));
    await act(async () => {
      slow.release({ status: 200, body: DOWN });
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: /Show more downstream/ }),
      ).not.toBeInTheDocument();
    });
  });

  it("hides Show more upstream when no table is at that depth and moves focus to the graph", async () => {
    const { user } = renderShell(TAB, { routes: { [ROUTE]: answering({ upstream2: UP }) } });
    await region();

    await user.click(screen.getByRole("button", { name: "Show more upstream" }));

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /Show more upstream/ })).not.toBeInTheDocument();
    });
    expect(await region()).toHaveFocus();
    expect(screen.getByRole("button", { name: "Show more downstream" })).toBeVisible();
  });

  it("hides Show more downstream the same way", async () => {
    const { user, router } = renderShell(TAB, {
      routes: { [ROUTE]: answering({ downstream2: DOWN }) },
    });
    await region();

    await user.click(screen.getByRole("button", { name: "Show more downstream" }));

    expect(router.state.location.search).toBe("?downstream=2");
    await waitFor(async () => {
      expect(await region()).toHaveFocus();
    });
    expect(screen.queryByRole("button", { name: /Show more downstream/ })).not.toBeInTheDocument();
  });

  it("offers no step up when nothing is upstream", async () => {
    renderShell(TAB, { routes: { [ROUTE]: answering({ upstream1: lineage([]) }) } });
    await region();

    expect(screen.queryByRole("button", { name: "Show more upstream" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show more downstream" })).toBeVisible();
  });

  it("reads bad depths in the address as one step and caps at ten", async () => {
    const far = lineage([graphNode("table", "gold.far_away", 10)]);
    const { server } = renderShell(`${TAB}?upstream=abc&downstream=12`, {
      routes: { [ROUTE]: answering({ downstream10: far }) },
    });

    await region();

    expect(depths(server, "upstream")).toEqual(["1"]);
    expect(depths(server, "downstream")).toEqual(["10"]);
    // Ten steps is the most the server walks, so there is no further step.
    expect(screen.queryByRole("button", { name: "Show more downstream" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show more upstream" })).toBeVisible();
  });

  it("opens the full-screen view and returns focus to its button", async () => {
    const { user } = renderShell(TAB);
    await region();
    const open = screen.getByRole("button", { name: "Full screen" });

    await user.click(open);

    const dialog = await screen.findByRole("dialog", { name: "Lineage of fact_sales" });
    expect(dialog.querySelector("svg")).not.toBeNull();
    // The drawing keeps its natural size in a labelled, focusable region that scrolls, and a line
    // for screen readers points to the list.
    const scrolling = within(dialog).getByRole("region", {
      name: "Lineage of fact_sales, full screen",
    });
    expect(scrolling).toHaveAttribute("tabindex", "0");
    expect(scrolling.querySelector("svg")).not.toBeNull();
    expect(
      within(dialog).getByText("The same lineage is in the list on the tab, below the drawing."),
    ).toHaveClass("visually-hidden");
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(open).toHaveFocus();
    });

    await user.click(open);
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Close" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(open).toHaveFocus();
    });
    await user.click(open);
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Close dialog" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(open).toHaveFocus();
    });
  });

  it("marks hidden characters of the table's name in the regions and the dialog's heading", async () => {
    const { user } = renderShell(TAB, {
      routes: {
        [`GET ${TABLE_PATH}`]: { status: 200, body: table({ name: "fact_\u202Esales" }) },
      },
    });
    await screen.findByRole("region", { name: "Lineage of fact_U+202Esales" });

    await user.click(screen.getByRole("button", { name: "Full screen" }));

    const dialog = await screen.findByRole("dialog", { name: "Lineage of fact_U+202Esales" });
    expect(
      within(dialog).getByRole("region", { name: "Lineage of fact_U+202Esales, full screen" }),
    ).toBeInTheDocument();
    expect(within(dialog).getByRole("heading").textContent).not.toContain("\u202E");
  });

  it("opens a table from the drawing without loading the page again", async () => {
    const { router } = renderShell(TAB);
    const path = "/catalog/prod/staging/stg_sales";

    // A click with a modifier is the browser's: a new tab or window.
    for (const modifier of ["ctrlKey", "metaKey", "shiftKey", "altKey"]) {
      expect(fireEvent.click(await boxLink(path), { [modifier]: true })).toBe(true);
    }
    expect(fireEvent.click(await boxLink(path), { button: 1 })).toBe(true);
    expect(router.state.location.pathname).toBe(TAB);

    expect(fireEvent.click(await boxLink(path))).toBe(false);

    expect(router.state.location.pathname).toBe(path);
  });

  it("leaves a key on a link in the drawing to the browser: keyboard users open tables from the list", async () => {
    const { router } = renderShell(TAB);
    const link = await boxLink("/catalog/prod/staging/stg_sales");

    expect(fireEvent.keyDown(link, { key: "Enter" })).toBe(true);

    expect(router.state.location.pathname).toBe(TAB);
  });

  it("lays out a large lineage once per answer, not on every render", async () => {
    const slow = held();
    const { user } = renderShell(TAB, {
      routes: {
        [ROUTE]: (request) =>
          request.path.includes("direction=upstream&depth=2")
            ? slow.route()
            : answering({ upstream1: LARGE })(request),
      },
    });
    counted.layouts = 0;
    expect([LARGE.nodes.length - 1, LARGE.edges.length]).toEqual([400, 650]);
    // Plain selectors: role queries over a drawing and list this large cost seconds each.
    await waitFor(() => {
      // The table itself, the 150 tables of the large answer and the one downstream.
      expect(document.querySelectorAll(".lineage-list > li")).toHaveLength(152);
    });
    expect(counted.layouts).toBe(1);
    const step = screen.getByText("Show more upstream").closest("button") as HTMLButtonElement;

    await user.click(step);

    expectPending(step);
    expect(counted.layouts).toBe(1);
    await act(async () => {
      slow.release({ status: 200, body: UP2 });
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(counted.layouts).toBe(2);
    });
  });

  it("shows no hidden count", async () => {
    renderShell(TAB);
    await region();

    const tab = screen.getByRole("region", { name: "Lineage" });
    // The step buttons say "Show more upstream"; no count of what is left out.
    const text = tab.textContent.replace(/Show more (up|down)stream/g, "");
    expect(text).not.toMatch(/hidden|not shown|more/i);
  });

  it("says nothing is there for a reader who sees no builder", async () => {
    renderShell(TAB, { routes: { [ROUTE]: { status: 200, body: lineage([]) } } });

    expect(await screen.findByText("Nothing upstream or downstream.")).toBeVisible();
    expect(screen.queryByRole("region", { name: "Lineage of fact_sales" })).toBeNull();
    expect(
      within(screen.getByRole("region", { name: "Lineage" })).queryByRole("button"),
    ).toBeNull();
  });

  it("shows what depends on a table even when it has no lineage", async () => {
    renderShell(TAB, { routes: { [ROUTE]: { status: 200, body: lineage([]) } } });

    expect(await screen.findByText("Nothing upstream or downstream.")).toBeVisible();
    const impact = await screen.findByRole("region", {
      name: "If this table changes: 6 things depend on it",
    });
    expect(
      within(impact).getByRole("link", { name: "analytics/daily_sales_rollup" }),
    ).toBeVisible();
  });

  it("says when only the first 500 nodes each way are shown", async () => {
    renderShell(TAB, {
      routes: { [ROUTE]: answering({ upstream1: { ...UP, next_cursor: "next" } }) },
    });
    await region();

    expect(screen.getByText("Showing the first 500 nodes each way.")).toBeVisible();
  });

  it("names the cause and offers Try again when lineage cannot be read", async () => {
    let failing = true;
    const { user } = renderShell(TAB, {
      routes: {
        [ROUTE]: (request) =>
          failing
            ? { status: 503, body: { detail: "The graph is rebuilding." } }
            : answering({})(request),
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("The graph is rebuilding.");
    failing = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));

    const drawing = await region();
    expect(drawing.parentElement).toHaveFocus();
  });

  it("reads the run lineage again with Try again", async () => {
    let failing = true;
    const { server, user } = renderShell(TAB, {
      routes: {
        [ROUTE]: (request) =>
          failing
            ? { status: 503, body: { detail: "The graph is rebuilding." } }
            : answering({})(request),
        [`GET ${TABLE_PATH}/lineage`]: () =>
          failing
            ? { status: 503, body: { detail: "The graph is rebuilding." } }
            : { status: 200, body: RUN_LINEAGE },
      },
    });
    const runPath = `${TABLE_PATH}/lineage?direction=upstream&depth=1`;
    expect(await screen.findByRole("alert")).toHaveTextContent("The graph is rebuilding.");
    const before = server.sent.filter((request) => request.path === runPath).length;
    failing = false;

    await user.click(screen.getByRole("button", { name: "Try again" }));

    await region();
    const list = screen.getByRole("list", { name: "Lineage as a list" });
    expect(await within(list).findByRole("link", { name: /^last written/ })).toHaveAttribute(
      "href",
      `/jobs/prod/runs/${WRITING_RUN}`,
    );
    expect(server.sent.filter((request) => request.path === runPath).length).toBeGreaterThan(
      before,
    );
  });

  it("says when each input last fed the table, from the table's run lineage", async () => {
    const { server } = renderShell(TAB);

    await region();

    const list = screen.getByRole("list", { name: "Lineage as a list" });
    expect(await within(list).findByRole("link", { name: /^last written/ })).toHaveAttribute(
      "href",
      `/jobs/prod/runs/${WRITING_RUN}`,
    );
    expect(server.sent.map((request) => request.path)).toContain(
      `${TABLE_PATH}/lineage?direction=upstream&depth=1`,
    );
  });

  it.each([
    [500, "The server could not answer."],
    [403, "You may not read this table's lineage."],
  ])(
    "still draws and lists the lineage when the run lineage cannot be read (%i)",
    async (status, detail) => {
      runReads.sent.length = 0;
      const runLineage = held();
      renderShell(TAB, { routes: { [`GET ${TABLE_PATH}/lineage`]: runLineage.route } });
      await region();
      expect(runReads.sent.length).toBeGreaterThan(0);

      // The refusal comes only now, and the test waits until every read of it has failed and
      // the tab has handled the failure, before it looks for what the failure must not show.
      await act(async () => {
        runLineage.release({ status, body: { detail } });
        const settled = await Promise.allSettled(runReads.sent);
        expect(settled.every((read) => read.status === "rejected")).toBe(true);
      });

      const list = screen.getByRole("list", { name: "Lineage as a list" });
      expect(within(list).getByText(/built by job/)).toBeVisible();
      expect(list).not.toHaveTextContent("last written");
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.queryByText(detail)).toBeNull();
    },
  );
});
