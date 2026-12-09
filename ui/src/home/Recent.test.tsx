import { cleanup, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";

import { preloadJobsScreen } from "../test/jobs";
import { renderShell } from "../test/render";

const AT = "2026-11-10T08:00:00Z";

const RECENT = [
  { kind: "table", environment: "prod", ref: "gold.station_ranking", opened_at: AT },
  { kind: "query", environment: "dev", ref: "3f9c2a1b-77d0-4c1e-9a55-0c4f5b2e8d11", opened_at: AT },
  { kind: "job", environment: "prod", ref: "analytics/daily_sales", opened_at: AT },
  { kind: "run", environment: "prod", ref: "8d2e4f60-1b3a-4c5d-8e9f-a0b1c2d3e4f5", opened_at: AT },
];

/**
 * The recently opened region.
 *
 * @returns The region.
 */
async function region(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "Recently opened" });
}

describe("Recent", () => {
  beforeAll(preloadJobsScreen);

  it("shows a kind it does not know by its code, opening nothing", async () => {
    const newer = [{ kind: "model", environment: "prod", ref: "gold.churn", opened_at: AT }];
    renderShell("/", {
      routes: { "GET /api/v1/principals/admin/recent": { status: 200, body: newer } },
    });

    const list = await region();
    const row = (await within(list).findByText("gold.churn")).closest("tr") as HTMLElement;
    expect(within(row).getByText("model")).toBeInTheDocument();
    expect(within(row).queryByRole("link")).toBeNull();
    expect(list).not.toHaveTextContent("home.recent");
  });

  it("says that opened tables appear here, and that the rest follows later", async () => {
    renderShell("/");

    const list = await region();
    await within(list).findByText(/Nothing opened yet/);
    // Only the table page records an open so far: say so.
    expect(list).toHaveTextContent(
      "Nothing opened yet. The tables, queries, jobs and runs you open will show here.",
    );
  });

  it("invites to the Catalog while nothing was opened", async () => {
    const { user, router } = renderShell("/");

    const list = await region();
    expect(await within(list).findByText(/Nothing opened yet/)).toBeVisible();
    await user.click(within(list).getByRole("link", { name: "Find a table in the Catalog" }));
    // The Catalog is loaded on demand: the router waits for its chunk before it moves.
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/catalog");
    });
  });

  it.each([
    ["gold.station_ranking", "Table", "prod", "/catalog/prod/gold/station_ranking"],
    ["Query 3f9c2a1b", "Query", "dev", "/queries/dev/runs/3f9c2a1b-77d0-4c1e-9a55-0c4f5b2e8d11"],
    ["analytics/daily_sales", "Job", "prod", "/jobs/prod/job/analytics/daily_sales"],
    ["Run 8d2e4f60", "Run", "prod", "/jobs/prod/runs/8d2e4f60-1b3a-4c5d-8e9f-a0b1c2d3e4f5"],
  ])("lists %s with its kind and environment, and opens it", async (name, kind, env, path) => {
    const { user, router, server } = renderShell("/", {
      routes: { "GET /api/v1/principals/admin/recent": { status: 200, body: RECENT } },
    });

    const link = await within(await region()).findByRole("link", { name });
    const row = link.closest("tr") as HTMLElement;
    expect(within(row).getByText(kind)).toBeInTheDocument();
    expect(within(row).getByText(env)).toHaveClass("env-label");
    expect(server.sent.some((request) => request.path === "/api/v1/principals/admin/recent")).toBe(
      true,
    );

    await user.click(link);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(path);
    });
    cleanup();
  });

  it("shows a table without a namespace as plain text, with no link", async () => {
    renderShell("/", {
      routes: {
        "GET /api/v1/principals/admin/recent": {
          status: 200,
          body: [{ kind: "table", environment: "prod", ref: "orphan", opened_at: AT }],
        },
      },
    });

    const list = await region();
    expect(await within(list).findByText("orphan")).toBeVisible();
    expect(within(list).queryByRole("link", { name: "orphan" })).not.toBeInTheDocument();
  });

  it("marks hidden characters in a table's name and environment", async () => {
    renderShell("/", {
      routes: {
        "GET /api/v1/principals/admin/recent": {
          status: 200,
          body: [
            {
              kind: "table",
              environment: "pr\u2066od",
              ref: "gold.fact_\u202Eselas",
              opened_at: AT,
            },
            { kind: "table", environment: "prod", ref: "or\u202Ephan", opened_at: AT },
          ],
        },
      },
    });

    const list = await region();
    const link = await within(list).findByRole("link", { name: "gold.fact_U+202Eselas" });
    expect(link.closest("tr")).toHaveTextContent("prU+2066od");
    expect(
      within(list).getByText("U+202E", { selector: "span.row-name > .char-mark" }),
    ).toBeVisible();
    expect(list).toHaveTextContent("orU+202Ephan");
    expect(list.textContent).not.toMatch(/[\u202E\u2066]/u);
  });
});
