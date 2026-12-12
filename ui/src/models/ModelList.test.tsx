import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import { aModel, modelRoutes, pageOf } from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";
import { ModelList } from "./ModelList";

const LIST = "/api/v1/environments/prod/models";

/**
 * Renders the list at an address.
 *
 * @param path - The address, with its query.
 * @param routes - Routes that differ.
 * @returns The router, the fake server and a user-event session.
 */
function renderAt(path: string, routes: Record<string, FakeRoute> = {}) {
  const server = fakeServer(modelRoutes(routes));
  const router = createMemoryRouter(
    [
      { path: "/models", element: <ModelList /> },
      { path: "/models/:environment/:namespace/:name", element: <p>model page</p> },
    ],
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  return { router, server, user: userEvent.setup() };
}

/**
 * The paths of the list reads sent so far.
 *
 * @param server - The fake server.
 * @param server.sent - What it was sent.
 * @returns The paths.
 */
function listReads(server: { sent: { path: string }[] }): string[] {
  return server.sent.map((request) => request.path).filter((path) => path.startsWith(LIST));
}

describe("the Models list", () => {
  it("lists each model with its champion, challenger, drift, versions, format and last training", async () => {
    renderAt("/models?env=prod");

    const link = await screen.findByRole("link", { name: "gold.churn_model" });
    const row = link.closest("tr") as HTMLTableRowElement;
    const cells = within(row).getAllByRole("cell");
    expect(cells.map((cell) => cell.textContent)).toEqual([
      "gold.churn_model",
      "3",
      "5",
      "Needs a look",
      "7",
      expect.stringContaining("skops"),
      expect.stringMatching(/ago/),
      "›",
    ]);
    expect(screen.getByText("1 model")).toBeInTheDocument();
    expect(screen.getAllByRole("columnheader").map((head) => head.textContent)).toEqual([
      "Name",
      "Champion",
      "Challenger",
      "Drift",
      "Versions",
      "Format",
      "Last trained",
      "Open",
    ]);
  });

  it("marks a model with a version that runs code when loaded", async () => {
    renderAt("/models?env=prod", {
      [`GET ${LIST}`]: pageOf([
        aModel(),
        aModel({ name: "safe_model", runs_code_versions: 0, pointers: {}, drift: null }),
      ]),
    });

    const risky = (await screen.findByRole("link", { name: "gold.churn_model" })).closest("tr");
    const safe = screen.getByRole("link", { name: "gold.safe_model" }).closest("tr");
    expect(within(risky as HTMLElement).getByText("Runs code when loaded")).toBeInTheDocument();
    expect(within(safe as HTMLElement).queryByText("Runs code when loaded")).toBeNull();
    // A model with no pointer and no scored version says so in words, never with a blank cell.
    expect(within(safe as HTMLElement).getByText("Not scored")).toBeInTheDocument();
    expect(within(safe as HTMLElement).getAllByText("None")).toHaveLength(2);
  });

  it("searches by name and filters by namespace through the address", async () => {
    const { router, server, user } = renderAt("/models?env=prod", {
      [`GET ${LIST}`]: (request) =>
        request.path.includes("cursor=")
          ? pageOf([aModel({ name: "later_model" })])
          : pageOf([aModel()], "c2"),
    });
    await screen.findByRole("link", { name: "gold.churn_model" });
    // A second page read with the cursor of the first, unfiltered list.
    await user.click(screen.getByRole("button", { name: "Show more" }));
    await screen.findByRole("link", { name: "gold.later_model" });

    await user.type(screen.getByRole("searchbox", { name: "Find a model by name" }), "churn");
    await waitFor(() => {
      expect(router.state.location.search).toBe("?env=prod&q=churn");
    });
    await user.click(screen.getByRole("button", { name: /Namespace/ }));
    await user.click(await screen.findByRole("option", { name: "gold" }));
    await waitFor(() => {
      expect(router.state.location.search).toBe("?env=prod&namespace=gold&q=churn");
    });
    await waitFor(() => {
      expect(listReads(server)).toContain(`${LIST}?limit=100&namespace=gold&q=churn`);
    });
    // A cursor belongs to the filter it was read with: a new text or namespace starts again.
    expect(listReads(server)).toEqual([
      `${LIST}?limit=100`,
      `${LIST}?limit=100&cursor=c2`,
      `${LIST}?limit=100&q=churn`,
      `${LIST}?limit=100&namespace=gold&q=churn`,
    ]);
  });

  it("reads the next page and keeps 'The first 100 models' while more can be read", async () => {
    const hundred = Array.from({ length: 100 }, (_, index) =>
      aModel({ name: `model_${String(index).padStart(3, "0")}` }),
    );
    const { user } = renderAt("/models?env=prod", {
      [`GET ${LIST}`]: (request) =>
        request.path.includes("cursor=")
          ? pageOf([aModel({ name: "model_100" })])
          : pageOf(hundred, "c2"),
    });

    expect(await screen.findByText("The first 100 models")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("101 models")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "gold.model_100" })).toBeInTheDocument();
  });

  it("says no model is readable here without saying none exist", async () => {
    renderAt("/models?env=prod", { [`GET ${LIST}`]: pageOf([]) });

    expect(
      await screen.findByText("There is no model in prod that you may read."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/no models exist|has no models/i)).toBeNull();
  });

  it("asks for an environment and never reads one the person may not read", async () => {
    const { server } = renderAt("/models?env=secret");

    expect(
      await screen.findByText("Models are listed per environment. Choose one:"),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "prod" })).toHaveAttribute("href", "/models?env=prod");
    expect(listReads(server)).toEqual([]);
  });

  it("opens a model from anywhere on its row", async () => {
    const { router, user } = renderAt("/models?env=prod");

    await user.click(await screen.findByText("Needs a look"));

    expect(router.state.location.pathname).toBe("/models/prod/gold/churn_model");
  });
});
