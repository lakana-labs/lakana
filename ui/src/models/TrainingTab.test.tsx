import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import {
  aColumnProfile,
  aProfile,
  aVersion,
  MODEL_API,
  modelRoutes,
  TRAINED,
} from "../test/models";
import { fakeServer, type FakeRoute } from "../test/server";
import { AreaScreen } from "./ModelsScreen";

const TRAINING = "/models/prod/gold/churn_model/versions/7/training";

/**
 * Renders a version's Training data tab.
 *
 * @param routes - Routes that differ.
 * @returns The fake server and a user-event session.
 */
function renderTraining(routes: Record<string, FakeRoute> = {}) {
  const server = fakeServer(modelRoutes(routes));
  const router = createMemoryRouter([{ path: "/models/*", element: <AreaScreen /> }], {
    initialEntries: [TRAINING],
  });
  render(<RouterProvider router={router} />);
  return { server, user: userEvent.setup() };
}

/**
 * The texts of a table's body rows.
 *
 * @param table - The table.
 * @returns Each row's text.
 */
function rowsOf(table: HTMLElement): (string | null)[] {
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => row.textContent);
}

describe("a version's training data", () => {
  it("shows only the training tables the record holds and links nothing else", async () => {
    const { server } = renderTraining();

    const sets = await screen.findByRole("region", { name: "Training sets" });
    await screen.findByText(/rows profiled/);
    const inputs = screen.getByRole("region", { name: "Inputs" });
    const links = [sets, inputs].flatMap((panel) =>
      within(panel)
        .getAllByRole("link")
        .map((link) => link.getAttribute("href")),
    );
    expect(new Set(links)).toEqual(
      new Set([
        "/catalog/prod/gold/churn_labels",
        "/catalog/prod/gold/customer_features",
        "/catalog/prod/gold/plans",
      ]),
    );
    // monthly_spend comes from a table the record leaves out: a feature, never a table.
    const features = screen.getByRole("table", { name: "Features" });
    expect(rowsOf(features)).toEqual(["tenure_monthsint", "planstring", "monthly_spenddouble"]);
    expect(screen.queryByText(/payments/)).toBeNull();
    expect(screen.queryByText("Restricted")).toBeNull();
    expect(server.sent.map((request) => request.path)).toEqual([
      `${MODEL_API}/versions/7`,
      `${MODEL_API}/versions/7/profile`,
    ]);
  });

  it("shows the snapshots each input read", async () => {
    renderTraining();

    const inputs = await screen.findByRole("table", { name: "Inputs" });
    expect(rowsOf(inputs)).toEqual([
      "traingold.churn_labelsTraining setgold.churn_labels4589123456789012345gold.customer_features4589123456789012346",
      "plansgold.plansTablegold.plansNo snapshot",
    ]);
  });

  it("shows the restricted tables only when the answer lists them", async () => {
    renderTraining({
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, { ...TRAINED, restricted: ["gold.customer_features"] }),
      },
    });

    const restricted = await screen.findByRole("region", { name: "Restricted" });
    expect(
      within(restricted).getByText(
        "A row filter or column mask applied to the training read of these tables.",
      ),
    ).toBeInTheDocument();
    expect(
      within(restricted).getByRole("link", { name: "gold.customer_features" }),
    ).toHaveAttribute("href", "/catalog/prod/gold/customer_features");
  });

  it("opens a feature's frozen profile in place", async () => {
    const { user } = renderTraining();

    const profile = await screen.findByRole("region", { name: "Profile" });
    expect(await within(profile).findByText(/120,000 rows/)).toBeInTheDocument();
    const show = within(profile).getByRole("button", { name: "Show profile of tenure_months" });
    expect(show).toHaveAttribute("aria-expanded", "false");
    await user.click(show);

    expect(show).toHaveAttribute("aria-expanded", "true");
    expect(within(profile).getByRole("table", { name: "Deciles" })).toBeInTheDocument();
    const spend = within(profile).getByRole("button", {
      name: "Show profile of monthly_spend",
    });
    await user.click(spend);
    expect(
      within(profile).getByText("A policy restricted this column when it was profiled."),
    ).toBeInTheDocument();
    await user.click(show);
    expect(show).toHaveAttribute("aria-expanded", "false");
  });

  it.each([
    ["due", "Being profiled"],
    ["failed", "Profiling failed"],
    ["none", "Trained before profiles were kept"],
    ["archived", "archived"],
  ])(
    "words each profile state and shows one it does not know as sent (%s)",
    async (state, words) => {
      renderTraining({
        [`GET ${MODEL_API}/versions/7/profile`]: {
          status: 200,
          body: aProfile({ state: state as "due", training_sets: [] }),
        },
      });

      const profile = await screen.findByRole("region", { name: "Profile" });
      expect(await within(profile).findByText(words)).toBeInTheDocument();
      expect(within(profile).queryByText(/models\./)).toBeNull();
    },
  );

  it("names the profile's state and its time apart", async () => {
    renderTraining();

    const profile = await screen.findByRole("region", { name: "Profile" });
    await within(profile).findByText(/rows profiled/);
    expect(within(profile).getAllByText("Profiled")).toHaveLength(1);
    expect(within(profile).getByText("Profiled at")).toBeInTheDocument();
  });

  it("says when the profile could not be read, and keeps the record", async () => {
    renderTraining({
      [`GET ${MODEL_API}/versions/7/profile`]: { status: 500, body: { detail: "Down." } },
    });

    const profile = await screen.findByRole("region", { name: "Profile" });
    expect(await within(profile).findByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Features" })).toBeInTheDocument();
  });

  it("says in words what the record and the profile leave unknown", async () => {
    renderTraining({
      [`GET ${MODEL_API}/versions/7`]: {
        status: 200,
        body: aVersion(7, {
          ...TRAINED,
          features: [{ name: "tenure_months", type: null }],
          training_sets: [
            {
              parameter: "train",
              spine: "gold.churn_labels",
              time: "as_of",
              tables: [{ table: "gold.customer_features", key: [], time: null, columns: [] }],
            },
          ],
        }),
      },
      [`GET ${MODEL_API}/versions/7/profile`]: {
        status: 200,
        body: aProfile({
          training_sets: [
            { parameter: "train", rows: null, sampled: null, columns: [] },
            {
              parameter: "holdout",
              rows: 2_000,
              sampled: 1_000,
              columns: [aColumnProfile("tenure_months", { nulls: null })],
            },
          ],
        }),
      },
    });

    const features = await screen.findByRole("table", { name: "Features" });
    expect(rowsOf(features)).toEqual(["tenure_months–Not known"]);
    const tables = screen.getByRole("table", { name: "Feature tables of train" });
    expect(within(tables).getAllByText("None")).toHaveLength(2);
    expect(within(tables).getByText("None: the table keeps history")).toBeInTheDocument();
    const profile = screen.getByRole("region", { name: "Profile" });
    expect(
      await within(profile).findByText(
        "The server cannot read this training set's stored profile.",
      ),
    ).toBeInTheDocument();
    expect(
      within(profile).getByText("2,000 rows profiled; values from a sample of 1,000."),
    ).toBeInTheDocument();
    const holdout = within(profile).getByRole("table", { name: "Profile of holdout" });
    expect(within(holdout).getByText("Not known")).toBeInTheDocument();
  });

  it("says a version has no training set and no input in words", async () => {
    renderTraining({
      [`GET ${MODEL_API}/versions/7`]: { status: 200, body: aVersion(7) },
    });

    expect(
      await screen.findByText("The record names no training set you may read."),
    ).toBeInTheDocument();
    expect(screen.getByText("The record names no input you may read.")).toBeInTheDocument();
    expect(screen.getByText("The record names no feature.")).toBeInTheDocument();
  });
});
