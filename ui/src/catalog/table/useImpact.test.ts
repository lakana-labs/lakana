import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { GraphOut } from "../../api";
import { held, type HeldRoute } from "../../test/pending";
import { fakeServer, type FakeServer } from "../../test/server";
import { graphNode, IMPACT, IMPACT_PATH } from "../../test/table";
import { useImpact } from "./useImpact";

/** A last page with one downstream table. */
const LAST: GraphOut = {
  nodes: [graphNode("table", "gold.sales.weekly", 2)],
  edges: [],
  next_cursor: null,
};

/** The other table's first page: the first four nodes of the fact table's. */
const OTHER = IMPACT.nodes.slice(0, 4);

/**
 * A server whose first pages answer at once, the fact table's with cursor `c2` and the other
 * table's ({@link OTHER}) with `c3`, and whose next pages wait until released.
 *
 * @returns The server and the two held next pages.
 */
function serving(): { server: FakeServer; c2: HeldRoute; c3: HeldRoute } {
  const c2 = held();
  const c3 = held();
  const server = fakeServer({
    [`GET ${IMPACT_PATH}`]: (request) => {
      if (request.path.includes("cursor=c2")) {
        return c2.route();
      }
      if (request.path.includes("cursor=c3")) {
        return c3.route();
      }
      const other = request.path.includes("other");
      return other
        ? { status: 200, body: { ...IMPACT, nodes: OTHER, next_cursor: "c3" } }
        : { status: 200, body: { ...IMPACT, next_cursor: "c2" } };
    },
  });
  return { server, c2, c3 };
}

/**
 * Starts at the fact table, asks for its next page, then moves to another table and asks for
 * that one's next page.
 *
 * @returns The hook's result.
 */
async function movedWhileReading(): Promise<{ current: ReturnType<typeof useImpact> }> {
  const { result, rerender } = renderHook(({ start }) => useImpact("prod", start), {
    initialProps: { start: "table:fact" },
  });
  await waitFor(() => {
    expect(result.current.more).toBe(true);
  });
  act(() => {
    result.current.loadMore();
  });
  expect(result.current.loadingMore).toBe(true);
  rerender({ start: "table:other" });
  await waitFor(() => {
    expect(result.current.nodes).toHaveLength(OTHER.length);
  });
  expect(result.current.loadingMore).toBe(false);
  act(() => {
    result.current.loadMore();
  });
  return result;
}

describe("useImpact", () => {
  it("drops a next page that arrives for another start", async () => {
    const { c2, c3 } = serving();
    const result = await movedWhileReading();

    await act(async () => {
      c2.release({ status: 200, body: { ...LAST, nodes: [graphNode("table", "gold.old", 2)] } });
      await Promise.resolve();
    });
    expect(result.current.loadingMore).toBe(true);
    await act(async () => {
      c3.release({ status: 200, body: LAST });
      await Promise.resolve();
    });

    expect(result.current.nodes?.map((node) => node.name)).toEqual([
      ...OTHER.map((node) => node.name),
      "gold.sales.weekly",
    ]);
    expect(result.current.loadingMore).toBe(false);
    expect(result.current.more).toBe(false);
  });

  it("drops a failure that arrives for another start, and reads nothing past the last page", async () => {
    const { server, c2, c3 } = serving();
    const result = await movedWhileReading();

    await act(async () => {
      c2.release({ status: 503, body: { detail: "The walk ran past its time." } });
      await Promise.resolve();
    });
    expect(result.current.error).toBeNull();
    await act(async () => {
      c3.release({ status: 200, body: LAST });
      await Promise.resolve();
    });
    act(() => {
      result.current.loadMore();
    });

    expect(server.sent.filter((request) => request.path.includes("cursor="))).toHaveLength(2);
  });

  it("shows nothing of the old start while the new one reads, and asks the new one for no next page", async () => {
    const other = held();
    const server = fakeServer({
      [`GET ${IMPACT_PATH}`]: (request) =>
        request.path.includes("other")
          ? other.route()
          : { status: 200, body: { ...IMPACT, next_cursor: "c2" } },
    });
    const { result, rerender } = renderHook(({ start }) => useImpact("prod", start), {
      initialProps: { start: "table:fact" },
    });
    await waitFor(() => {
      expect(result.current.more).toBe(true);
    });

    rerender({ start: "table:other" });
    expect(result.current.nodes).toBeUndefined();
    expect(result.current.more).toBe(false);
    act(() => {
      result.current.loadMore();
    });
    expect(server.sent.filter((request) => request.path.includes("cursor="))).toEqual([]);

    await act(async () => {
      other.release({ status: 200, body: { ...IMPACT, nodes: OTHER, next_cursor: "c3" } });
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(result.current.nodes).toHaveLength(OTHER.length);
    });
    expect(result.current.more).toBe(true);
  });

  it("says why the new start's first page failed, with no rows of the old one", async () => {
    fakeServer({
      [`GET ${IMPACT_PATH}`]: (request) =>
        request.path.includes("other")
          ? { status: 503, body: { detail: "The walk ran past its time." } }
          : { status: 200, body: { ...IMPACT, next_cursor: "c2" } },
    });
    const { result, rerender } = renderHook(({ start }) => useImpact("prod", start), {
      initialProps: { start: "table:fact" },
    });
    await waitFor(() => {
      expect(result.current.nodes).toHaveLength(IMPACT.nodes.length);
    });

    rerender({ start: "table:other" });
    await waitFor(() => {
      expect(result.current.error).not.toBeNull();
    });

    expect(result.current.nodes).toBeUndefined();
    expect(result.current.more).toBe(false);
  });

  it("drops the old start's failure while the new one reads", async () => {
    const other = held();
    fakeServer({
      [`GET ${IMPACT_PATH}`]: (request) =>
        request.path.includes("other")
          ? other.route()
          : { status: 503, body: { detail: "The walk ran past its time." } },
    });
    const { result, rerender } = renderHook(({ start }) => useImpact("prod", start), {
      initialProps: { start: "table:fact" },
    });
    await waitFor(() => {
      expect(result.current.error).not.toBeNull();
    });

    rerender({ start: "table:other" });

    expect(result.current.error).toBeNull();
    expect(result.current.nodes).toBeUndefined();
    await act(async () => {
      other.release({ status: 200, body: { ...IMPACT, nodes: OTHER } });
      await Promise.resolve();
    });
  });

  it("asks once for the next page while it is on its way", async () => {
    const { server, c2 } = serving();
    const { result } = renderHook(() => useImpact("prod", "table:fact"));
    await waitFor(() => {
      expect(result.current.more).toBe(true);
    });

    act(() => {
      result.current.loadMore();
      result.current.loadMore();
    });
    act(() => {
      result.current.loadMore();
    });
    await act(async () => {
      c2.release({ status: 200, body: LAST });
      await Promise.resolve();
    });

    expect(server.sent.filter((request) => request.path.includes("cursor="))).toHaveLength(1);
    expect(result.current.nodes).toHaveLength(IMPACT.nodes.length + 1);
  });
});
