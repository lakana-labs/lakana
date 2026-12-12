import { render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import {
  aVersion,
  anAbTest,
  MISSING,
  MODEL_API,
  modelRoutes,
  pageOf,
  REFUSED,
} from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";
import { AreaScreen } from "./ModelsScreen";

const PAGE = "/models/prod/gold/churn_model";
const TEST_API = `${MODEL_API}/ab-tests/retention_jan`;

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
  return { server };
}

describe("a model's A/B tests", () => {
  it("lists running and ended tests with their shares", async () => {
    renderAt(`${PAGE}/ab-tests`);

    const running = (await screen.findByRole("link", { name: "retention_jan" })).closest("tr");
    const runningPill = within(running as HTMLElement)
      .getByText("Running")
      .closest(".pill");
    expect(runningPill).toHaveClass("status-label");
    expect(runningPill?.querySelector(".status-glyph-running")).not.toBeNull();
    expect(running).toHaveTextContent("Challenger 10 %");
    const ended = screen.getByRole("link", { name: "retention_dec" }).closest("tr");
    expect(within(ended as HTMLElement).getByText("Ended")).toHaveClass("pill-neutral");
    expect(ended).toHaveTextContent("Challenger 5 %");
    expect(screen.getByRole("link", { name: "retention_jan" })).toHaveAttribute(
      "href",
      `${PAGE}/ab-tests/retention_jan`,
    );
    expect(screen.getByText("2 A/B tests")).toBeInTheDocument();
  });

  it("says a model has no A/B test", async () => {
    renderAt(`${PAGE}/ab-tests`, { [`GET ${MODEL_API}/ab-tests`]: pageOf([]) });

    expect(
      await screen.findByText(
        "This model has no A/B test in prod. A deploy starts one from the project's lakana.yaml.",
      ),
    ).toBeInTheDocument();
  });
});

describe("an A/B test's page", () => {
  it("shows a test's sizes, history and runs", async () => {
    renderAt(`${PAGE}/ab-tests/retention_jan`);

    expect(
      await screen.findByRole("heading", { level: 1, name: "A/B test retention_jan" }),
    ).toBeInTheDocument();
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByRole("link", { name: "gold.churn_model" })).toHaveAttribute(
      "href",
      PAGE,
    );
    expect(screen.getByRole("region", { name: "Facts" })).toHaveTextContent(
      /at commit 4f9d2a7 by ana\.nowak/u,
    );
    const sizes = screen.getByRole("region", { name: "Group sizes" });
    const rows = within(sizes).getAllByRole("row").slice(1);
    expect(rows.map((row) => row.textContent)).toEqual([
      "Challengergold.churn_scores4,8124,812",
      "Championgold.churn_scores43,39043,390",
    ]);
    expect(within(sizes).getAllByRole("link", { name: "gold.churn_scores" })[0]).toHaveAttribute(
      "href",
      "/catalog/prod/gold/churn_scores",
    );
    expect(within(sizes).getByRole("link", { name: "Run 9c8b7a6d" })).toHaveAttribute(
      "href",
      "/jobs/prod/runs/9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
    );

    const history = await screen.findByRole("region", { name: "2 changes" });
    const changes = within(history).getAllByRole("row").slice(1);
    expect(changes[0]).toHaveTextContent(/^Share changedChallenger 5 %Challenger 10 %5 %/);
    expect(changes[1]).toHaveTextContent(/^Started–NoneChallenger 5 %5 %/);

    const runs = await screen.findByRole("region", { name: "2 sizes" });
    expect(within(runs).getAllByRole("row")).toHaveLength(3);
  });

  it("counts prediction tables the reader may not read without naming them", async () => {
    renderAt(`${PAGE}/ab-tests/retention_jan`, {
      [`GET ${TEST_API}`]: { status: 200, body: anAbTest({ hidden_tables: 1 }) },
      [`GET ${TEST_API}/runs`]: {
        status: 200,
        body: { items: [], next_cursor: null, hidden_tables: 1 },
      },
    });

    const sizes = await screen.findByRole("region", { name: "Group sizes" });
    expect(
      within(sizes).getByText("1 prediction table you may not read is left out."),
    ).toBeInTheDocument();
    // The runs count the same table under their own list, once their page is read.
    await waitFor(() => {
      expect(screen.getAllByText("1 prediction table you may not read is left out.")).toHaveLength(
        2,
      );
    });
  });

  it("says a test has no scoring run yet", async () => {
    renderAt(`${PAGE}/ab-tests/retention_jan`, {
      [`GET ${TEST_API}`]: { status: 200, body: anAbTest({ sizes: null }) },
      [`GET ${TEST_API}/runs`]: {
        status: 200,
        body: { items: [], next_cursor: null, hidden_tables: 0 },
      },
    });

    expect(
      await screen.findByText(
        "No scoring run of this test has written a prediction table you may read yet.",
      ),
    ).toBeInTheDocument();
    expect(await screen.findByText("No scoring run is recorded.")).toBeInTheDocument();
  });

  it.each([
    ["missing", MISSING],
    ["refused", REFUSED],
  ])("refuses a test alike when it is %s, with one read", async (_case, answer) => {
    const { server } = renderAt(`${PAGE}/ab-tests/retention_jan`, { [`GET ${TEST_API}`]: answer });

    expect(
      await screen.findByText("You may not read this model, or there is no such page."),
    ).toBeInTheDocument();
    expect(server.sent.map((request) => request.path)).toEqual([TEST_API]);
  });
});

describe("a version's page", () => {
  it("shows a version's facts, and a pickle's warning with its sentence", async () => {
    renderAt(`${PAGE}/versions/5`, {
      [`GET ${MODEL_API}/versions/5`]: {
        status: 200,
        body: aVersion(5, { format: "pickle", runs_code: true, pointers: ["challenger"] }),
      },
    });

    expect(await screen.findByRole("heading", { level: 1, name: "Version 5" })).toBeInTheDocument();
    expect(screen.getByText("Runs code when loaded")).toBeInTheDocument();
    expect(
      screen.getByText(
        /Loading it runs code it carries; load it only if you trust whoever may deploy the asset that trains it\./,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("pickle")).toBeInTheDocument();
    expect(screen.getByText("Challenger")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "4f9d2a7" })).toHaveAttribute(
      "href",
      "/jobs/prod/versions/2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
    );
  });

  it.each([
    ["missing", MISSING],
    ["refused", REFUSED],
  ])("refuses a version alike when it is %s, with one read", async (_case, answer) => {
    const { server } = renderAt(`${PAGE}/versions/5`, {
      [`GET ${MODEL_API}/versions/5`]: answer,
    });

    expect(
      await screen.findByText("You may not read this model, or there is no such page."),
    ).toBeInTheDocument();
    expect(server.sent.map((request) => request.path)).toEqual([`${MODEL_API}/versions/5`]);
  });

  it("reads no version for an address that names none", () => {
    const { server } = renderAt(`${PAGE}/versions/seven`);

    expect(
      screen.getByRole("heading", { level: 1, name: "This page does not exist" }),
    ).toBeInTheDocument();
    expect(server.sent).toEqual([]);
  });

  it("shows a version's unknown facts as not known, and no pointer as none", async () => {
    renderAt(`${PAGE}/versions/current`, {
      [`GET ${MODEL_API}/versions/current`]: {
        status: 200,
        body: aVersion(7, {
          library: null,
          library_version: null,
          model_class: null,
          commit_sha: null,
          created_by: null,
          run_id: null,
        }),
      },
    });

    // The heading names the number once the version is read.
    expect(await screen.findByRole("heading", { level: 1, name: "Version 7" })).toBeInTheDocument();
    const facts = screen.getByRole("region", { name: "Facts" });
    // Library, class, by, run and commit.
    expect(within(facts).getAllByText("Not known")).toHaveLength(5);
    expect(within(facts).getByText("None")).toBeInTheDocument();
  });

  it("says when a version was deleted and by whom", async () => {
    renderAt(`${PAGE}/versions/2`, {
      [`GET ${MODEL_API}/versions/2`]: {
        status: 200,
        body: aVersion(2, { deleted_at: "2026-12-05T09:00:00Z", deleted_by: "ana.nowak" }),
      },
    });

    const facts = await screen.findByRole("region", { name: "Facts" });
    expect(within(facts).getByText("Deleted")).toBeInTheDocument();
    expect(within(facts).getByText("ana.nowak")).toBeInTheDocument();
  });

  it("names a library without its version when none is sent", async () => {
    renderAt(`${PAGE}/versions/5`, {
      [`GET ${MODEL_API}/versions/5`]: {
        status: 200,
        body: aVersion(5, { library: "lightgbm", library_version: null }),
      },
    });

    expect(await screen.findByText("lightgbm")).toBeInTheDocument();
  });

  it("reads no version for a number larger than any version", () => {
    const { server } = renderAt(`${PAGE}/versions/2147483648`);

    expect(
      screen.getByRole("heading", { level: 1, name: "This page does not exist" }),
    ).toBeInTheDocument();
    expect(server.sent).toEqual([]);
  });

  it("says when a version could not be read", async () => {
    renderAt(`${PAGE}/versions/5`, {
      [`GET ${MODEL_API}/versions/5`]: { status: 500, body: { detail: "The database is down." } },
    });

    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("a test's page, read in part", () => {
  it("says when the test could not be read", async () => {
    renderAt(`${PAGE}/ab-tests/retention_jan`, {
      [`GET ${TEST_API}`]: { status: 500, body: { detail: "The database is down." } },
    });

    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("shows a test with no arms, and a table name it cannot split as sent", async () => {
    renderAt(`${PAGE}/ab-tests/retention_jan`, {
      [`GET ${TEST_API}`]: {
        status: 200,
        body: anAbTest({
          arms: {},
          started_by: null,
          sizes: {
            run_id: null,
            recorded_at: "2026-12-11T05:00:00Z",
            arms: [{ arm: "champion", table: "scores", entities: 10, rows: 10 }],
          },
        }),
      },
    });

    const facts = await screen.findByRole("region", { name: "Facts" });
    expect(within(facts).getByText("None")).toBeInTheDocument();
    // Who started it is not known: the line names the commit alone.
    expect(within(facts).getByText(/at commit/)).not.toHaveTextContent(/\bby\b/);
    const sizes = screen.getByRole("region", { name: "Group sizes" });
    expect(within(sizes).getByText("scores")).not.toHaveAttribute("href");
    expect(within(sizes).queryByRole("link", { name: "scores" })).toBeNull();
  });
});
