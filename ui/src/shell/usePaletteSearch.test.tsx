import { renderHook, waitFor } from "@testing-library/react";
import { StrictMode, type ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { rememberSearchEnvironment } from "../search/useSearchEnvironment";
import { ENVIRONMENTS } from "../test/jobs";
import { aTableHit, kindsOf } from "../test/search";
import { type FakeRoute, fakeServer } from "../test/server";
import { usePaletteSearch } from "./usePaletteSearch";

const PROD = "GET /api/v1/environments/prod/search/kinds";
const DEV = "GET /api/v1/environments/dev/search/kinds";
const LIST = "GET /api/v1/environments";
const ADDRESS = "/catalog/prod/gold/station_ranking";
const SOME = kindsOf({ table: { count: 1, results: [aTableHit()] } });

/**
 * A router at an address, optionally under StrictMode.
 *
 * @param path - The address.
 * @param strict - Whether to mount under StrictMode.
 * @returns The wrapper component.
 */
function at(path: string, strict = false): (props: { children: ReactNode }) => ReactNode {
  return function Wrapper({ children }) {
    const inner = <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>;
    return strict ? <StrictMode>{inner}</StrictMode> : inner;
  };
}

/**
 * The fake server of a test.
 *
 * @param routes - What differs from the default: a list of two environments and a hit in prod.
 * @returns The server.
 */
function serve(routes: Record<string, FakeRoute> = {}): ReturnType<typeof fakeServer> {
  return fakeServer({
    [LIST]: { status: 200, body: ENVIRONMENTS },
    [PROD]: { status: 200, body: SOME },
    ...routes,
  });
}

/**
 * The searches the server saw.
 *
 * @param server - The fake server.
 * @returns Their paths.
 */
function searches(server: ReturnType<typeof fakeServer>): string[] {
  return server.sent.filter((r) => r.path.includes("/search/kinds")).map((r) => r.path);
}

describe("usePaletteSearch", () => {
  it("stays idle under two characters", async () => {
    const server = serve();
    const { result, rerender } = renderHook(({ q }) => usePaletteSearch(q), {
      wrapper: at(ADDRESS),
      initialProps: { q: "s" },
    });

    expect(result.current).toEqual({ state: "idle" });
    await new Promise((resolve) => setTimeout(resolve, 400));
    rerender({ q: " s " });
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(result.current).toEqual({ state: "idle" });
    expect(searches(server)).toEqual([]);
  });

  it("searches the address's environment after the pause, three per kind", async () => {
    const server = serve();
    const { result } = renderHook(() => usePaletteSearch("sta"), { wrapper: at(ADDRESS) });

    expect(result.current).toEqual({ state: "waiting", environment: "prod" });
    expect(searches(server)).toEqual([]);
    await waitFor(() => {
      expect(result.current.state).toBe("found");
    });

    expect(searches(server)).toEqual(["/api/v1/environments/prod/search/kinds?q=sta&per_kind=3"]);
    if (result.current.state === "found") {
      expect(result.current.matches.total).toBe(1);
      expect(result.current.module.findForPalette).toBeTypeOf("function");
    }
  });

  it("falls back to the remembered, then the first environment", async () => {
    const server = serve({ [DEV]: { status: 200, body: SOME } });
    rememberSearchEnvironment("prod");
    const remembered = renderHook(() => usePaletteSearch("sta"), { wrapper: at("/jobs") });
    await waitFor(() => {
      expect(remembered.result.current.state).toBe("found");
    });
    expect(searches(server)).toEqual(["/api/v1/environments/prod/search/kinds?q=sta&per_kind=3"]);
    remembered.unmount();

    window.localStorage.clear();
    const first = renderHook(() => usePaletteSearch("sta"), { wrapper: at("/jobs") });
    await waitFor(() => {
      expect(first.result.current.state).toBe("found");
    });
    expect(searches(server).at(-1)).toBe("/api/v1/environments/dev/search/kinds?q=sta&per_kind=3");
  });

  it("stays idle when there is no environment", async () => {
    const server = serve({ [LIST]: { status: 200, body: [] } });
    const { result } = renderHook(() => usePaletteSearch("sta"), { wrapper: at("/jobs") });

    await waitFor(() => {
      expect(server.sent.some((r) => r.path === "/api/v1/environments")).toBe(true);
    });
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(result.current).toEqual({ state: "idle" });
    expect(searches(server)).toEqual([]);
  });

  it("aborts the older request and keeps only the newest answer", async () => {
    let release: () => void = () => undefined;
    const slow = new Promise<void>((resolve) => {
      release = resolve;
    });
    const server = serve({
      [PROD]: async (request) => {
        if (request.path.includes("q=sta&")) {
          await slow;
          return { status: 200, body: kindsOf({ table: { count: 9, results: [aTableHit()] } }) };
        }
        return { status: 200, body: SOME };
      },
    });
    const { result, rerender } = renderHook(({ q }) => usePaletteSearch(q), {
      wrapper: at(ADDRESS),
      initialProps: { q: "sta" },
    });
    await waitFor(() => {
      expect(searches(server)).toHaveLength(1);
    });

    rerender({ q: "stat" });
    await waitFor(() => {
      expect(result.current.state).toBe("found");
    });
    release();
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(server.sent.find((r) => r.path.includes("q=sta&"))?.signal?.aborted).toBe(true);
    if (result.current.state === "found") {
      expect(result.current.matches.q).toBe("stat");
      expect(result.current.matches.total).toBe(1);
    }
  });

  it("drops the failure of an older request too", async () => {
    let release: () => void = () => undefined;
    const slow = new Promise<void>((resolve) => {
      release = resolve;
    });
    const server = serve({
      [PROD]: async (request) => {
        if (request.path.includes("q=sta&")) {
          await slow;
          return { status: 503, body: { detail: "Down." } };
        }
        return { status: 200, body: SOME };
      },
    });
    const { result, rerender } = renderHook(({ q }) => usePaletteSearch(q), {
      wrapper: at(ADDRESS),
      initialProps: { q: "sta" },
    });
    await waitFor(() => {
      expect(searches(server)).toHaveLength(1);
    });

    rerender({ q: "stat" });
    await waitFor(() => {
      expect(result.current.state).toBe("found");
    });
    release();
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(result.current.state).toBe("found");
  });

  it("gives the server's refusal for a 422 and none for a 503", async () => {
    serve({ [PROD]: { status: 422, body: { detail: "The text has a hidden character." } } });
    const refused = renderHook(() => usePaletteSearch("sta"), { wrapper: at(ADDRESS) });
    await waitFor(() => {
      expect(refused.result.current.state).toBe("failed");
    });
    expect(refused.result.current).toEqual({
      state: "failed",
      environment: "prod",
      refusal: "The text has a hidden character.",
    });
    refused.unmount();

    serve({ [PROD]: { status: 503, body: { detail: "Down." } } });
    const down = renderHook(() => usePaletteSearch("sta"), { wrapper: at(ADDRESS) });
    await waitFor(() => {
      expect(down.result.current.state).toBe("failed");
    });
    expect(down.result.current).toEqual({ state: "failed", environment: "prod", refusal: null });
  });

  it("reads once per text in StrictMode", async () => {
    const server = serve();
    const { result } = renderHook(() => usePaletteSearch("sta"), {
      wrapper: at(ADDRESS, true),
    });

    await waitFor(() => {
      expect(result.current.state).toBe("found");
    });

    expect(searches(server)).toHaveLength(1);
  });
});
