import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import {
  aProfile,
  ARTIFACT_API,
  aVersion,
  MISSING,
  MODEL_API,
  modelRoutes,
  REFUSED,
} from "../test/models";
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
  return { server, router };
}

describe("a version's Overview", () => {
  it("shows format, run, commit, params and metrics of a version", async () => {
    renderAt(`${PAGE}/versions/7`);

    expect(await screen.findByRole("heading", { level: 1, name: "Version 7" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent(
      "Models›gold.churn_model›Version 7",
    );
    const facts = await screen.findByRole("region", { name: "Facts" });
    expect(within(facts).getByText("skops")).toBeInTheDocument();
    expect(within(facts).getByText("scikit-learn 1.7.2")).toBeInTheDocument();
    expect(within(facts).getByRole("link", { name: "Run 1a2b3c4d" })).toHaveAttribute(
      "href",
      "/jobs/prod/runs/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
    );
    expect(within(facts).getByRole("link", { name: "4f9d2a7" })).toHaveAttribute(
      "href",
      "/jobs/prod/versions/2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
    );
    expect(
      within(facts).getByText(
        "Params and metrics are rows of gold.churn_model__params and gold.churn_model__metrics.",
      ),
    ).toBeInTheDocument();

    const metrics = screen.getByRole("table", { name: "Metrics" });
    expect(
      within(metrics)
        .getAllByRole("row")
        .slice(1)
        .map((row) => row.textContent),
    ).toEqual(["auc0.871", "precision0.64", "recall0.58", "log_loss0.33"]);
    const params = screen.getByRole("table", { name: "Params" });
    expect(
      within(params)
        .getAllByRole("row")
        .slice(1)
        .map((row) => row.textContent),
    ).toEqual(["n_estimators200", "learning_rate0.05"]);
    expect(await screen.findByText("model.skops")).toBeInTheDocument();
  });

  it("says whether the params and metrics were written to the model's tables", async () => {
    renderAt(`${PAGE}/versions/7`, {
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, { tracked: false, params: {}, metrics: {} }),
      },
    });

    const facts = await screen.findByRole("region", { name: "Facts" });
    expect(within(facts).getByText("Not written to the model's tables yet.")).toBeInTheDocument();
    expect(screen.getByText("The training run logged no metric.")).toBeInTheDocument();
    expect(screen.getByText("The training run logged no param.")).toBeInTheDocument();
  });

  it("leaves out whether the params and metrics were written for an older version", async () => {
    renderAt(`${PAGE}/versions/7`, {
      [`GET ${MODEL_API}/versions/7`]: { status: 200, body: aVersion(7, { tracked: null }) },
    });

    const facts = await screen.findByRole("region", { name: "Facts" });
    expect(within(facts).queryByText("Tracked")).toBeNull();
  });

  it("marks a pickle version as running code when loaded, with the sentence", async () => {
    renderAt(`${PAGE}/versions/5`, {
      [`GET ${MODEL_API}/versions/5`]: {
        status: 200,
        body: aVersion(5, { format: "pickle", runs_code: true, pointers: ["challenger"] }),
      },
    });

    expect(await screen.findByRole("heading", { level: 1, name: "Version 5" })).toBeInTheDocument();
    expect(await screen.findByText("Runs code when loaded")).toBeInTheDocument();
    expect(
      screen.getByText(
        /Loading it runs code it carries; load it only if you trust whoever may deploy the asset that trains it\./,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("pickle")).toBeInTheDocument();
    expect(screen.getByText("Challenger")).toBeInTheDocument();
  });

  it("opens the current version from /versions/current", async () => {
    const { server } = renderAt(`${PAGE}/versions/current`, {
      [`GET ${MODEL_API}/versions/current`]: { status: 200, body: aVersion(7) },
    });

    expect(await screen.findByRole("heading", { level: 1, name: "Version 7" })).toBeInTheDocument();
    expect(server.sent[0]?.path).toBe(`${MODEL_API}/versions/current`);
    const tabs = screen.getByRole("navigation", { name: "The version's tabs" });
    expect(within(tabs).getByRole("link", { name: "Training data" })).toHaveAttribute(
      "href",
      `${PAGE}/versions/current/training`,
    );
  });

  it.each([
    ["missing", MISSING],
    ["refused", REFUSED],
  ])(
    "refuses alike a version that is missing and one the person may not read (%s)",
    async (_case, answer) => {
      const { server } = renderAt(`${PAGE}/versions/5`, {
        [`GET ${MODEL_API}/versions/5`]: answer,
      });

      expect(
        await screen.findByText("You may not read this model, or there is no such page."),
      ).toBeInTheDocument();
      expect(server.sent.map((request) => request.path)).toEqual([`${MODEL_API}/versions/5`]);
    },
  );

  it("shows a version with no drift and no profile in words", async () => {
    const user = userEvent.setup();
    renderAt(`${PAGE}/versions/7`, {
      [`GET ${MODEL_API}/versions/7`]: { status: 200, body: aVersion(7, { drift: null }) },
      [`GET ${MODEL_API}/versions/7/profile`]: {
        status: 200,
        body: aProfile({ state: "none", profiled_at: null, training_sets: [] }),
      },
    });

    const facts = await screen.findByRole("region", { name: "Facts" });
    expect(within(facts).getByText("No results yet")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Training data" }));
    expect(await screen.findByText("Trained before profiles were kept")).toBeInTheDocument();
  });

  it("lists 40 metrics and 300 features without cutting a name", async () => {
    const user = userEvent.setup();
    const long = (index: number): string =>
      `customer_${"lifetime_".repeat(6)}feature_${String(index)}`;
    renderAt(`${PAGE}/versions/7`, {
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, {
          metrics: Object.fromEntries(
            Array.from({ length: 40 }, (_, index) => [`metric_${String(index)}`, index / 10]),
          ),
          features: Array.from({ length: 300 }, (_, index) => ({
            name: long(index),
            type: "double",
          })),
        }),
      },
    });

    const metrics = await screen.findByRole("table", { name: "Metrics" });
    expect(within(metrics).getAllByRole("row")).toHaveLength(41);
    expect(within(metrics).getByText("metric_39")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Training data" }));
    const features = await screen.findByRole("table", { name: "Features" });
    expect(within(features).getAllByRole("row")).toHaveLength(301);
    expect(within(features).getByText(long(299))).toBeInTheDocument();
  });

  it("shows the not-found state for a tab a version does not have", () => {
    const { server } = renderAt(`${PAGE}/versions/7/files`);

    expect(
      screen.getByRole("heading", { level: 1, name: "This page does not exist" }),
    ).toBeInTheDocument();
    expect(server.sent).toEqual([]);
  });
});

describe("a version's facts", () => {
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

  it("says in the Files panel when the version's files are gone", async () => {
    renderAt(`${PAGE}/versions/7`, {
      [`GET ${ARTIFACT_API}/versions/7`]: {
        status: 404,
        body: { type: "NotFoundError", detail: "Version 7 of gold.churn_model was deleted." },
      },
    });

    const files = await screen.findByRole("region", { name: "Files" });
    expect(await within(files).findByRole("alert")).toHaveTextContent(
      "Version 7 of gold.churn_model was deleted.",
    );
  });

  it("says when a version could not be read", async () => {
    renderAt(`${PAGE}/versions/5`, {
      [`GET ${MODEL_API}/versions/5`]: { status: 500, body: { detail: "The database is down." } },
    });

    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
