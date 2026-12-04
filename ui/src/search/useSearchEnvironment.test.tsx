import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakeServer } from "../test/server";
import { rememberSearchEnvironment, useSearchEnvironment } from "./useSearchEnvironment";

/**
 * An environment as the server lists it.
 *
 * @param name - Its name.
 * @returns The answer's entry.
 */
function listed(name: string): Record<string, unknown> {
  return {
    name,
    storage_root: `s3://lakana/${name}`,
    storage_secret_ref: null,
    is_protected: false,
    properties: {},
    retention_days: null,
    deleted_at: null,
    purge_after: null,
  };
}

/**
 * A fake server that lists these environments.
 *
 * @param names - The environments the person may read.
 * @returns The fake server.
 */
function serve(...names: string[]): ReturnType<typeof fakeServer> {
  return fakeServer({ "GET /api/v1/environments": { status: 200, body: names.map(listed) } });
}

describe("useSearchEnvironment", () => {
  it("takes the asked environment even when it is not listed", async () => {
    serve("dev", "prod");
    const { result } = renderHook(() => useSearchEnvironment("staging"));

    expect(result.current.environment).toBe("staging");
    await waitFor(() => {
      expect(result.current.environments?.map((choice) => choice.name)).toEqual(["dev", "prod"]);
    });
    expect(result.current.environment).toBe("staging");
  });

  it("takes the remembered one when it is still listed", async () => {
    serve("dev", "prod");
    rememberSearchEnvironment("prod");
    const { result } = renderHook(() => useSearchEnvironment(null));

    expect(result.current.environment).toBeNull();
    await waitFor(() => {
      expect(result.current.environment).toBe("prod");
    });
  });

  it("else the first listed", async () => {
    serve("dev", "prod");
    rememberSearchEnvironment("gone");
    const { result } = renderHook(() => useSearchEnvironment(null));

    await waitFor(() => {
      expect(result.current.environment).toBe("dev");
    });
  });

  it("gives none when the person may read no environment", async () => {
    serve();
    const { result } = renderHook(() => useSearchEnvironment(null));

    await waitFor(() => {
      expect(result.current.environments).toEqual([]);
    });
    expect(result.current.environment).toBeNull();
  });

  it("says why the list could not be read, and reads it again on request", async () => {
    const server = fakeServer({
      "GET /api/v1/environments": { status: 503, body: { detail: "x" } },
    });
    const { result } = renderHook(() => useSearchEnvironment(null));

    await waitFor(() => {
      expect(result.current.failed).not.toBeNull();
    });
    expect(result.current.environments).toBeNull();
    server.route({ "GET /api/v1/environments": { status: 200, body: [listed("dev")] } });
    act(() => {
      result.current.reload();
    });
    await waitFor(() => {
      expect(result.current.environment).toBe("dev");
    });
    expect(result.current.failed).toBeNull();
  });

  it("reads the list once in StrictMode", async () => {
    const server = serve("dev");
    const { result } = renderHook(() => useSearchEnvironment(null), { reactStrictMode: true });

    await waitFor(() => {
      expect(result.current.environment).toBe("dev");
    });
    expect(server.sent.filter((request) => request.path === "/api/v1/environments")).toHaveLength(
      1,
    );
  });

  it("keeps the list once it was needed, as the need comes and goes", async () => {
    const server = serve("dev");
    const { result, rerender } = renderHook(({ needed }) => useSearchEnvironment(null, needed), {
      initialProps: { needed: false },
    });
    const listReads = (): number =>
      server.sent.filter((request) => request.path === "/api/v1/environments").length;

    rerender({ needed: true });
    await waitFor(() => {
      expect(result.current.environment).toBe("dev");
    });
    rerender({ needed: false });
    rerender({ needed: true });
    rerender({ needed: false });

    expect(listReads()).toBe(1);
    expect(result.current.environment).toBe("dev");
  });
});
