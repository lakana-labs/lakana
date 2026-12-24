import { cleanup, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { areasFor } from "../shell/areas";
import { anIndex } from "../test/packageIndexes";
import { renderShell } from "../test/render";
import { type FakeRoute, whoami } from "../test/server";
import { columnTexts, sortBy, sortState } from "../test/sorting";

const PATH = "/settings/package-indexes";

/** The team's index, with its password in `team-index`. */
const TEAM = anIndex();

/** A mirror of PyPI that asks for its token in `mirror-token`. */
const MIRROR = anIndex({
  id: "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b",
  name: "mirror",
  url: "https://artifacts.example.net/api/pypi/pypi-remote/simple",
  credential_secret: "mirror-token",
  created_at: "2026-10-12T08:00:00Z",
  updated_at: "2026-10-12T08:00:00Z",
});

/** An open index on the same host as the team's, asking for no credential. */
const OPEN = anIndex({
  id: "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
  name: "open-wheels",
  url: "https://wheels.example.com/simple",
  credential_secret: null,
  credential_environments: [],
});

/**
 * The list's answer.
 *
 * @param body - The indexes.
 * @returns The route.
 */
const listed = (body: unknown): Record<string, FakeRoute> => ({
  "GET /api/v1/package-indexes": { status: 200, body },
});

/**
 * The options of a person who reads dev and manages no package index.
 *
 * @param routes - More routes.
 * @returns The options of `renderShell`.
 */
function asReader(routes: Record<string, FakeRoute>): Parameters<typeof renderShell>[1] {
  return {
    access: areasFor(false),
    me: { name: "kim", admin: false },
    routes: {
      "GET /api/v1/whoami": {
        status: 200,
        body: whoami("kim", false, true, false, [], false, { readsEnvironments: true }),
      },
      ...routes,
    },
  };
}

/**
 * The options of a person who manages package indexes and reads no environment.
 *
 * @param routes - More routes.
 * @returns The options of `renderShell`.
 */
function asManager(routes: Record<string, FakeRoute>): Parameters<typeof renderShell>[1] {
  return {
    access: areasFor(false),
    me: { name: "mara", admin: false },
    routes: {
      "GET /api/v1/whoami": {
        status: 200,
        body: whoami("mara", false, true, false, [], false, {
          readsEnvironments: false,
          instanceActions: ["MANAGE_PACKAGE_INDEX"],
        }),
      },
      ...routes,
    },
  };
}

describe("PackageIndexesPlace", () => {
  it("lists each index with its URL and secret, each opening its page", async () => {
    const { user } = renderShell(PATH, {
      routes: {
        ...listed([MIRROR, TEAM]),
        "GET /api/v1/package-indexes/mirror": { status: 200, body: MIRROR },
      },
    });

    expect(
      await screen.findByRole("heading", { level: 1, name: "Package indexes" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/belong to the whole instance/)).toBeInTheDocument();
    const region = await screen.findByRole("region", { name: "Package indexes" });
    const rows = within(region)
      .getAllByRole("row")
      .slice(1)
      .map((row) => [...(row as HTMLTableRowElement).cells].map((cell) => cell.textContent));
    expect(rows).toEqual([
      ["mirror", "https://artifacts.example.net/api/pypi/pypi-remote/simple", "mirror-token", "›"],
      ["team", "https://pkgs.example.org/simple", "team-index", "›"],
    ]);
    expect(screen.getByText("2 package indexes")).toBeInTheDocument();
    expect(within(region).getByRole("link", { name: "team" })).toHaveAttribute(
      "href",
      "/settings/package-indexes/team",
    );

    await user.click(within(region).getByRole("link", { name: "mirror" }));

    expect(await screen.findByRole("heading", { level: 1, name: "mirror" })).toHaveFocus();
  });

  it("sorts by URL", async () => {
    const { user } = renderShell(PATH, { routes: listed([TEAM, MIRROR, OPEN]) });
    const region = await screen.findByRole("region", { name: "Package indexes" });

    await sortBy(user, region, "URL");

    expect(sortState(region, "URL")).toBe("ascending");
    expect(columnTexts(region)).toEqual(["mirror", "team", "open-wheels"]);
    await sortBy(user, region, "Credential secret");
    expect(columnTexts(region, 2)).toEqual(["mirror-token", "None", "team-index"]);
    await sortBy(user, region, "Name");
    expect(columnTexts(region)).toEqual(["mirror", "open-wheels", "team"]);
  });

  it("says None for an index that asks for no credential", async () => {
    renderShell(PATH, { routes: listed([OPEN]) });

    const region = await screen.findByRole("region", { name: "Package indexes" });
    expect(columnTexts(region, 2)).toEqual(["None"]);
  });

  it("marks a name with a hidden character", async () => {
    renderShell(PATH, { routes: listed([{ ...TEAM, name: "te‮am" }]) });

    const link = await screen.findByRole("link", { name: "teU+202Eam" });
    expect(link).toHaveAttribute("href", "/settings/package-indexes/te%E2%80%AEam");
  });

  it("keeps a long URL in its own cell, which wraps", async () => {
    const url = `https://pkgs.example.org/${"data-platform/".repeat(20)}simple`;
    renderShell(PATH, { routes: listed([{ ...TEAM, url }]) });

    const region = await screen.findByRole("region", { name: "Package indexes" });
    expect(within(region).getByText(url).closest("td")).toHaveClass("package-index-url");
  });

  it("says so when no index is registered, with the command for a reader", async () => {
    renderShell(PATH, asManager(listed([])));
    expect(await screen.findByText("No package index is registered yet.")).toBeInTheDocument();
    expect(screen.queryByText("lakana index list")).not.toBeInTheDocument();
    cleanup();

    renderShell(PATH, asReader(listed([])));
    expect(await screen.findByText("No package index is registered yet.")).toBeInTheDocument();
    expect(screen.getByText("lakana index list")).toBeInTheDocument();
  });

  it("offers Add index only to a manager of indexes", async () => {
    renderShell(PATH, asManager(listed([TEAM])));
    expect(await screen.findByRole("link", { name: "team" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add index" })).toBeInTheDocument();
    cleanup();

    renderShell(PATH, asReader(listed([TEAM])));
    expect(await screen.findByRole("link", { name: "team" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add index" })).not.toBeInTheDocument();
  });

  it("tells a manager of indexes how to add the first", async () => {
    renderShell(PATH, asManager(listed([])));

    expect(await screen.findByText(/Add the first with Add index/)).toBeInTheDocument();
  });

  it("says why a person without the right cannot see the list", async () => {
    const { server } = renderShell(
      PATH,
      asReader({
        "GET /api/v1/package-indexes": {
          status: 403,
          body: { code: "permission_denied", detail: "Not allowed." },
        },
      }),
    );

    await waitFor(() => {
      expect(server.sent.some((request) => request.path === "/api/v1/package-indexes")).toBe(true);
    });
    expect(
      await screen.findByText(
        "You may not see the package indexes: that needs reading an environment, or managing package indexes.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Package indexes" })).not.toBeInTheDocument();
  });

  it("shows the error state with Try again when the server cannot be reached", async () => {
    const { server, user } = renderShell(PATH, {
      routes: { "GET /api/v1/package-indexes": { status: 503, body: { detail: "down" } } },
    });

    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByText(/You may not see the package indexes/)).not.toBeInTheDocument();
    server.route(listed([TEAM]));
    await user.click(retry);

    expect(screen.getByRole("heading", { level: 1, name: "Package indexes" })).toHaveFocus();
    expect(await screen.findByRole("link", { name: "team" })).toBeInTheDocument();
  });
});
