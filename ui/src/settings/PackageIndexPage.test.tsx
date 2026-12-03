import { cleanup, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { anIndex } from "../test/packageIndexes";
import { renderShell } from "../test/render";
import { whoami } from "../test/server";

const PATH = "/settings/package-indexes/team";

describe("PackageIndexPage", () => {
  it("shows the URL, the secret's name and when it was registered and changed", async () => {
    renderShell(PATH, {
      routes: { "GET /api/v1/package-indexes/team": { status: 200, body: anIndex() } },
    });

    expect(await screen.findByRole("heading", { level: 1, name: "team" })).toBeInTheDocument();
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByRole("link", { name: "Settings" })).toHaveAttribute(
      "href",
      "/settings",
    );
    expect(within(crumbs).getByRole("link", { name: "Package indexes" })).toHaveAttribute(
      "href",
      "/settings/package-indexes",
    );
    const overview = await screen.findByRole("region", { name: "Overview" });
    const facts = [...overview.querySelectorAll("dt")].map((term) => [
      term.textContent,
      term.nextElementSibling?.textContent,
    ]);
    expect(facts.map(([term]) => term)).toEqual([
      "URL",
      "Credential secret",
      "Registered",
      "Last changed",
    ]);
    expect(facts[0]?.[1]).toBe("https://pkgs.example.org/simple");
    expect(facts[1]?.[1]).toBe("team-index");
    expect(facts[2]?.[1]).toMatch(/2026/);
    expect(facts[3]?.[1]).toMatch(/2026/);
    expect(facts[2]?.[1]).not.toBe(facts[3]?.[1]);
    expect(
      screen.getByRole("region", { name: "Credential in each environment" }),
    ).toBeInTheDocument();
  });

  it("offers Edit and Remove only to a manager of indexes", async () => {
    renderShell(PATH, {
      routes: {
        "GET /api/v1/package-indexes/team": { status: 200, body: anIndex() },
        "GET /api/v1/whoami": {
          status: 200,
          body: whoami("admin", true, true, true, [], true, {
            instanceActions: ["MANAGE_PACKAGE_INDEX"],
          }),
        },
      },
    });
    expect(
      await screen.findByRole("button", { name: "Edit package index team" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove package index team" })).toBeInTheDocument();
    cleanup();

    renderShell(PATH, {
      routes: { "GET /api/v1/package-indexes/team": { status: 200, body: anIndex() } },
    });
    expect(await screen.findByRole("region", { name: "Overview" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Edit package index/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove package index/ })).not.toBeInTheDocument();
  });

  it("says so for an index that does not exist, with the way back", async () => {
    const { server } = renderShell(PATH, {
      routes: {
        "GET /api/v1/package-indexes/team": {
          status: 404,
          body: { type: "NotFoundError", detail: "No package index named 'team'." },
        },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("No package index named 'team'.");
    expect(screen.getByRole("link", { name: "Back to Package indexes" })).toHaveAttribute(
      "href",
      "/settings/package-indexes",
    );
    expect(server.sent.some((request) => request.path === "/api/v1/package-indexes/team")).toBe(
      true,
    );
    expect(screen.queryByRole("region", { name: "Overview" })).not.toBeInTheDocument();
  });

  it("shows no credential panel for an index without a secret", async () => {
    renderShell(PATH, {
      routes: {
        "GET /api/v1/package-indexes/team": {
          status: 200,
          body: anIndex({ credential_secret: null, credential_environments: [] }),
        },
      },
    });

    const overview = await screen.findByRole("region", { name: "Overview" });
    await waitFor(() => {
      expect(within(overview).getByText("None")).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("region", { name: "Credential in each environment" }),
    ).not.toBeInTheDocument();
  });

  it("shows the error state with Try again when the server cannot be reached", async () => {
    const { server, user } = renderShell(PATH, {
      routes: { "GET /api/v1/package-indexes/team": { status: 503, body: { detail: "down" } } },
    });

    const retry = await screen.findByRole("button", { name: "Try again" });
    server.route({ "GET /api/v1/package-indexes/team": { status: 200, body: anIndex() } });
    await user.click(retry);

    expect(await screen.findByRole("region", { name: "Overview" })).toBeInTheDocument();
  });
});
