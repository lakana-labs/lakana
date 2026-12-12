import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import { aModel, aVersion, METRICS, MODEL_API, modelRoutes, pageOf, REFUSED } from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";
import { AreaScreen } from "./ModelsScreen";

const PAGE = "/models/prod/gold/churn_model";

/**
 * Renders the area at an address.
 *
 * @param path - The address.
 * @param routes - Routes that differ.
 * @returns The fake server.
 */
function renderAt(path: string, routes: Record<string, FakeRoute> = {}) {
  const server = fakeServer(modelRoutes(routes));
  const router = createMemoryRouter([{ path: "/models/*", element: <AreaScreen /> }], {
    initialEntries: [path],
  });
  render(<RouterProvider router={router} />);
  return Object.assign(server, { router });
}

/**
 * The text of each body row of a table.
 *
 * @param name - The table's name.
 * @returns The rows' texts.
 */
function rowsOf(name: string): (string | null)[] {
  return within(screen.getByRole("table", { name }))
    .getAllByRole("row")
    .slice(1)
    .map((row) => row.textContent);
}

/**
 * The versions the page read, in order.
 *
 * @param server - The fake server.
 * @param server.sent - What the page sent.
 * @returns Their paths below the model.
 */
function versionReads(server: { sent: { method: string; path: string }[] }): string[] {
  return server.sent
    .filter((sent) => sent.path.startsWith(`${MODEL_API}/versions`))
    .map((sent) => sent.path.slice(MODEL_API.length));
}

describe("the Compare page: versions side by side", () => {
  it("puts versions side by side on their metrics", async () => {
    const server = renderAt(`${PAGE}/compare?versions=3,5`, {
      [`GET ${MODEL_API}/versions/3`]: {
        status: 200,
        body: aVersion(3, { pointers: ["champion"], metrics: { auc: 0.84, recall: 0.61 } }),
      },
      [`GET ${MODEL_API}/versions/5`]: {
        status: 200,
        body: aVersion(5, { pointers: ["challenger"], metrics: { auc: 0.871, log_loss: 0.33 } }),
      },
    });

    expect(await screen.findByRole("heading", { level: 1, name: "Compare" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent(
      "Models›gold.churn_model›Compare",
    );
    const metrics = await screen.findByRole("table", { name: "Metrics" });
    expect(
      within(metrics)
        .getAllByRole("columnheader")
        .map((head) => head.textContent),
    ).toEqual(["Metric", "Version 3Champion", "Version 5Challenger"]);
    expect(rowsOf("Metrics")).toEqual([
      "auc0.840.871",
      "recall0.61–Not logged",
      "log_loss–Not logged0.33",
    ]);
    expect(versionReads(server)).toEqual(["/versions/3", "/versions/5"]);
  });

  it("defaults to champion against challenger", async () => {
    const server = renderAt(`${PAGE}/compare`);

    expect(await screen.findByRole("table", { name: "Metrics" })).toBeInTheDocument();
    expect(
      within(screen.getByRole("table", { name: "Metrics" }))
        .getAllByRole("columnheader")
        .map((head) => head.textContent),
    ).toEqual(["Metric", "Version 3Champion", "Version 5Challenger"]);
    expect(versionReads(server)).toEqual(["/versions/3", "/versions/5"]);
  });

  it("falls back to the newest two without pointers", async () => {
    const server = renderAt(`${PAGE}/compare`, {
      [`GET ${MODEL_API}`]: { status: 200, body: aModel({ pointers: { champion: 3 } }) },
      [`GET ${MODEL_API}/versions`]: pageOf([
        aVersion(9, { deleted_at: "2026-12-11T06:00:00Z" }),
        aVersion(8),
        aVersion(7),
        aVersion(6),
      ]),
      [`GET ${MODEL_API}/versions/8`]: { status: 200, body: aVersion(8) },
      [`GET ${MODEL_API}/versions/7`]: { status: 200, body: aVersion(7) },
    });

    expect(await screen.findByRole("table", { name: "Metrics" })).toBeInTheDocument();
    expect(versionReads(server)).toEqual(["/versions?limit=1000", "/versions/8", "/versions/7"]);
  });

  it("reads past the first page for the newest two live versions", async () => {
    const server = renderAt(`${PAGE}/compare`, {
      [`GET ${MODEL_API}`]: { status: 200, body: aModel({ pointers: {} }) },
      [`GET ${MODEL_API}/versions`]: (request) =>
        request.path.includes("cursor=")
          ? pageOf([aVersion(8), aVersion(7)])
          : pageOf([aVersion(9, { deleted_at: "2026-12-11T06:00:00Z" })], "next"),
      [`GET ${MODEL_API}/versions/8`]: { status: 200, body: aVersion(8) },
      [`GET ${MODEL_API}/versions/7`]: { status: 200, body: aVersion(7) },
    });

    expect(await screen.findByRole("table", { name: "Metrics" })).toBeInTheDocument();
    expect(versionReads(server)).toEqual([
      "/versions?limit=1000",
      "/versions?limit=1000&cursor=next",
      "/versions/8",
      "/versions/7",
    ]);
  });

  it("still lists the outcomes when the versions cannot be compared", async () => {
    const comparisons = {
      [`GET ${MODEL_API}/comparisons`]: {
        status: 200,
        body: { items: [METRICS], next_cursor: null, truncated: false },
      },
    };
    renderAt(`${PAGE}/compare?versions=2,3`, {
      ...comparisons,
      [`GET ${MODEL_API}/versions/2`]: {
        status: 200,
        body: aVersion(2, { deleted_at: "2026-12-05T09:00:00Z", deleted_by: "ana.nowak" }),
      },
    });
    expect(
      await screen.findByText("Version 2 is deleted, so it cannot be compared."),
    ).toBeInTheDocument();
    const deleted = await screen.findByRole("region", { name: "On outcomes" });
    expect(
      await within(deleted).findByRole("link", { name: "gold.churn_comparison" }),
    ).toBeVisible();
    cleanup();

    // The A/B test page links to the default pair (and #outcomes, whose scroll the outcome
    // tests check); a model with one live version has none.
    renderAt(`${PAGE}/compare`, {
      ...comparisons,
      [`GET ${MODEL_API}`]: { status: 200, body: aModel({ pointers: {} }) },
      [`GET ${MODEL_API}/versions`]: pageOf([aVersion(8)]),
    });
    expect(
      await screen.findByText(
        "This model has fewer than two live versions, so there is nothing to compare yet.",
      ),
    ).toBeInTheDocument();
    const few = await screen.findByRole("region", { name: "On outcomes" });
    expect(await within(few).findByRole("link", { name: "gold.churn_comparison" })).toBeVisible();
  });

  it("marks params that differ in words", async () => {
    renderAt(`${PAGE}/compare?versions=3,5`, {
      [`GET ${MODEL_API}/versions/3`]: {
        status: 200,
        body: aVersion(3, { params: { n_estimators: 200, learning_rate: 0.1 } }),
      },
    });

    expect(await screen.findByRole("table", { name: "Params" })).toBeInTheDocument();
    expect(rowsOf("Params")).toEqual(["n_estimators200200Same", "learning_rate0.10.05Differs"]);
    // A param that differs is a fact, not a warning: the pill claims no colour.
    expect(screen.getByText("Differs", { selector: ".pill" })).not.toHaveClass("pill-warn");
  });

  it("refuses one version or more than five with the next step", async () => {
    for (const versions of ["3", "1,2,3,4,5,6", "3,x"]) {
      const server = renderAt(`${PAGE}/compare?versions=${versions}`);
      expect(
        await screen.findByText("Pick 2 to 5 versions on the Versions tab."),
      ).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Open the Versions tab" })).toHaveAttribute(
        "href",
        `${PAGE}/versions`,
      );
      expect(versionReads(server)).toEqual([]);
      cleanup();
    }
  });

  it("says a deleted version cannot be compared", async () => {
    renderAt(`${PAGE}/compare?versions=2,3`, {
      [`GET ${MODEL_API}/versions/2`]: {
        status: 200,
        body: aVersion(2, { deleted_at: "2026-12-05T09:00:00Z", deleted_by: "ana.nowak" }),
      },
    });

    expect(
      await screen.findByText("Version 2 is deleted, so it cannot be compared."),
    ).toBeInTheDocument();
    expect(screen.getByText("Pick live versions on the Versions tab.")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Metrics" })).toBeNull();
  });

  it("says the same for a model that is missing and one the person may not read", async () => {
    const server = renderAt(`${PAGE}/compare?versions=3,5`, {
      [`GET ${MODEL_API}/versions/3`]: REFUSED,
      [`GET ${MODEL_API}/versions/5`]: REFUSED,
    });

    expect(
      await screen.findByText("You may not read this model, or there is no such page."),
    ).toBeInTheDocument();
    expect(server.sent.some((sent) => sent.path.includes("/comparisons"))).toBe(false);
  });
});

describe("the Versions tab: choosing versions to compare", () => {
  it("keeps the chosen live versions in the address and links Compare to them", async () => {
    const user = userEvent.setup();
    const { router } = renderAt(`${PAGE}/versions`);

    const compare = await screen.findByRole("link", { name: "Compare" });
    expect(compare).toHaveAttribute("href", `${PAGE}/compare`);
    await user.click(await screen.findByRole("checkbox", { name: "Pick version 3 to compare" }));
    // A deleted version cannot be picked.
    expect(screen.queryByRole("checkbox", { name: "Pick version 2 to compare" })).toBeNull();
    await user.click(screen.getByRole("checkbox", { name: "Pick version 5 to compare" }));

    expect(router.state.location.search).toBe("?pick=3%2C5");
    expect(router.state.location.pathname).toBe(`${PAGE}/versions`);
    expect(screen.getByRole("link", { name: "Compare 2 versions" })).toHaveAttribute(
      "href",
      `${PAGE}/compare?versions=3,5`,
    );
    await user.click(screen.getByRole("checkbox", { name: "Pick version 3 to compare" }));
    expect(screen.getByRole("link", { name: "Compare 1 version" })).toHaveAttribute(
      "href",
      `${PAGE}/compare?versions=5`,
    );
  });
});
