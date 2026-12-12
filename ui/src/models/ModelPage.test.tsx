import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import {
  aModel,
  aPointer,
  aVersion,
  MISSING,
  MODEL_API,
  modelRoutes,
  pageOf,
  REFUSED,
  VERSIONS,
} from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";
import { AreaScreen } from "./ModelsScreen";

/**
 * Renders the area at an address.
 *
 * @param path - The address.
 * @param routes - Routes that differ.
 * @returns The router, the fake server and a user-event session.
 */
function renderAt(path: string, routes: Record<string, FakeRoute> = {}) {
  const server = fakeServer(modelRoutes(routes));
  const router = createMemoryRouter([{ path: "/models/*", element: <AreaScreen /> }], {
    initialEntries: [path],
  });
  render(<RouterProvider router={router} />);
  return { router, server, user: userEvent.setup() };
}

const PAGE = "/models/prod/gold/churn_model";

describe("a model's page", () => {
  it("shows champion and challenger with the versions they name and their history", async () => {
    const { user } = renderAt(PAGE);

    expect(
      await screen.findByRole("heading", { level: 1, name: "gold.churn_model" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent("Models");
    const pointers = await screen.findByRole("region", { name: "Pointers" });
    const champion = (await within(pointers).findByText("Champion")).closest("tr") as HTMLElement;
    expect(within(champion).getByRole("link", { name: "Version 3" })).toHaveAttribute(
      "href",
      `${PAGE}/versions/3`,
    );
    const challenger = within(pointers).getByText("Challenger").closest("tr") as HTMLElement;
    expect(within(challenger).getByRole("link", { name: "Version 5" })).toBeInTheDocument();
    expect(within(champion).getByText("4f9d2a7")).toBeInTheDocument();
    expect(within(champion).getByText("ana.nowak")).toBeInTheDocument();

    await user.click(within(champion).getByRole("button", { name: "History of champion" }));
    const dialog = await screen.findByRole("dialog", { name: "History of champion" });
    const moves = await within(dialog).findAllByRole("row");
    expect(moves.slice(1).map((row) => row.textContent)).toEqual([
      expect.stringMatching(/^Moved13/),
      expect.stringMatching(/^Set–None1/),
    ]);
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  it("links a pointer to its version even when that version is on a later page", async () => {
    renderAt(PAGE, {
      [`GET ${MODEL_API}/pointers`]: pageOf([aPointer("champion", 1)]),
      [`GET ${MODEL_API}/versions`]: pageOf([aVersion(7)], "c2"),
    });

    expect(await screen.findByRole("link", { name: "Version 1" })).toHaveAttribute(
      "href",
      `${PAGE}/versions/1`,
    );
  });

  it("says a declared model has no version yet", async () => {
    renderAt(PAGE, {
      [`GET ${MODEL_API}`]: {
        status: 200,
        body: aModel({
          current_version: null,
          versions: 0,
          latest_format: null,
          runs_code_versions: 0,
          pointers: {},
          trained_at: null,
          drift: null,
        }),
      },
      [`GET ${MODEL_API}/pointers`]: pageOf([]),
      [`GET ${MODEL_API}/ab-tests`]: pageOf([]),
    });

    expect(
      await screen.findByText(
        "Not trained yet: a project declares this model, and its first training run stores version 1.",
      ),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(
        "No pointer stands on this model in prod. A deploy sets one from the project's lakana.yaml.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "No version this model is judged by was scored yet. A scoring run with drift on judges it.",
      ),
    ).toBeInTheDocument();
  });

  it("says every version is deleted when none is live", async () => {
    renderAt(PAGE, {
      [`GET ${MODEL_API}`]: {
        status: 200,
        body: aModel({ current_version: null, runs_code_versions: 0, trained_at: null }),
      },
    });

    expect(
      await screen.findByText(
        "Every version of this model is deleted. The next training run stores a new one.",
      ),
    ).toBeInTheDocument();
  });

  it("reads every page of versions", async () => {
    const first = Array.from({ length: 1000 }, (_, index) => aVersion(1500 - index));
    const second = Array.from({ length: 500 }, (_, index) => aVersion(500 - index));
    const { server, user } = renderAt(`${PAGE}/versions`, {
      [`GET ${MODEL_API}/versions`]: (request) =>
        request.path.includes("cursor=") ? pageOf(second) : pageOf(first, "c2"),
    });

    expect(await screen.findByText("The first 1,000 versions")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("1,500 versions")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "1" })).toHaveAttribute("href", `${PAGE}/versions/1`);
    expect(
      server.sent
        .map((request) => request.path)
        .filter((path) => path.startsWith(`${MODEL_API}/versions`)),
    ).toEqual([`${MODEL_API}/versions?limit=1000`, `${MODEL_API}/versions?limit=1000&cursor=c2`]);
  }, 20_000);

  it("shows a deleted version without a link", async () => {
    renderAt(`${PAGE}/versions`);

    const seven = await screen.findByRole("link", { name: "7" });
    expect(seven.closest("tr")).toHaveTextContent("0.871");
    const deleted = screen.getByText("2", { selector: "span.row-name" }).closest("tr");
    expect(within(deleted as HTMLElement).getByText("Deleted")).toBeInTheDocument();
    expect(within(deleted as HTMLElement).queryByRole("link")).toBeNull();
    // The metric columns are the newest version's first three, the same on every row.
    expect(screen.getAllByRole("columnheader").map((head) => head.textContent)).toEqual([
      "Version",
      "Pointers",
      "Format",
      "Created",
      "By",
      "Drift",
      "auc",
      "precision",
      "recall",
      "Open",
    ]);
    const pickle = screen.getByRole("link", { name: "6" }).closest("tr") as HTMLElement;
    expect(within(pickle).getByText("Runs code when loaded")).toBeInTheDocument();
    const challenger = screen.getByRole("link", { name: "5" }).closest("tr") as HTMLElement;
    expect(within(challenger).getByText("Challenger")).toBeInTheDocument();
    expect(within(challenger).getByText("Needs a look")).toBeInTheDocument();
    expect(VERSIONS).toHaveLength(7);
  });

  it.each([
    ["missing", MISSING],
    ["refused", REFUSED],
  ])(
    "says the same for a model that is missing and one the person may not read (%s)",
    async (_case, answer) => {
      const { server } = renderAt(PAGE, { [`GET ${MODEL_API}`]: answer });

      expect(
        await screen.findByText("You may not read this model, or there is no such page."),
      ).toBeInTheDocument();
      expect(
        screen.getByText(
          "Check the address. If the model exists, ask an administrator for READ_TABLE on gold.churn_model in prod.",
        ),
      ).toBeInTheDocument();
      expect(screen.queryByRole("navigation", { name: "The model's tabs" })).toBeNull();
      // One read, of the model itself: nothing else is asked to tell the two cases apart.
      expect(server.sent.map((request) => request.path)).toEqual([MODEL_API]);
    },
  );

  it("shows the running test and leaves the panel out when none runs", async () => {
    renderAt(PAGE);

    const panel = await screen.findByRole("region", { name: "A/B test" });
    expect(within(panel).getByRole("link", { name: "retention_jan" })).toHaveAttribute(
      "href",
      `${PAGE}/ab-tests/retention_jan`,
    );
    expect(panel).toHaveTextContent("Challenger 10 %");
    expect(panel).toHaveTextContent("challenger: 4,812 entities");
  });

  it("leaves the test panel out when no test runs", async () => {
    const { server } = renderAt(PAGE, { [`GET ${MODEL_API}/ab-tests`]: pageOf([]) });

    await screen.findByRole("region", { name: "Pointers" });
    await waitFor(() => {
      expect(server.sent.map((request) => request.path)).toContain(
        `${MODEL_API}/ab-tests?limit=100&status=running`,
      );
    });
    expect(screen.queryByRole("region", { name: "A/B test" })).toBeNull();
  });

  it("points to the Catalog for the model's files, access and deletion", async () => {
    renderAt(PAGE);

    expect(
      await screen.findByText("Files, access and deletion are in the Catalog."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Open gold.churn_model in the Catalog" }),
    ).toHaveAttribute("href", "/catalog/prod/gold/churn_model");
  });

  it("says how the model drifts, naming the version and its pointer", async () => {
    renderAt(PAGE);

    const panel = await screen.findByRole("region", { name: "Drift" });
    expect(within(panel).getByRole("link", { name: "Version 5 (Challenger)" })).toHaveAttribute(
      "href",
      `${PAGE}/versions/5`,
    );
    expect(panel).toHaveTextContent("2 columns need a look");
    expect(within(panel).getByText("Needs a look")).toBeInTheDocument();
  });
});
