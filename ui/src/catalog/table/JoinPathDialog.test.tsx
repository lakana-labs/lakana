import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";

import type { JoinPathsOut } from "../../api/graph";
import { references } from "../../test/manage";
import { renderShell, type RenderedShell } from "../../test/render";
import type { FakeAnswer, FakeRoute } from "../../test/server";
import { JOIN_PATH_PATH, joinPaths, joinStep, TABLE, TABLE_PATH } from "../../test/table";

/** The References tab of the fact table. */
const TAB = "/catalog/prod/gold.sales/fact_sales/references";

/** A step from the dimension of stores on to the dimension of regions. */
const TO_REGION = joinStep({
  reference: "reference:7d8e9f0a-1b2c-4d3e-9f4a-5b6c7d8e9f01",
  from_table: "table:0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d01",
  from_name: "gold.dim_store",
  to_table: "table:5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a01",
  to_name: "gold.dim_region",
  from_columns: ["region_id", "country"],
  to_columns: ["region_id", "country"],
});

/**
 * Opens the References tab and its join-path dialog, the route answering `answer`.
 *
 * @param answer - What the join-path route answers.
 * @param routes - Other routes of the server.
 * @returns The shell and the dialog.
 */
async function openDialog(
  answer: FakeRoute = { status: 200, body: joinPaths() },
  routes: Record<string, FakeRoute> = {},
): Promise<RenderedShell & { readonly dialog: HTMLElement }> {
  const shell = renderShell(TAB, {
    routes: {
      [`GET ${TABLE_PATH}/references`]: { status: 200, body: references() },
      [`GET ${JOIN_PATH_PATH}`]: answer,
      ...routes,
    },
  });
  await shell.user.click(await screen.findByRole("button", { name: "How does this join to…" }));
  // The title comes with the dialog, so it is named at once; what is under the title loads on
  // demand, so the field may come a moment later.
  const dialog = await screen.findByRole("dialog", {
    name: "How fact_sales joins to another table",
  });
  await within(dialog).findByRole("combobox", { name: "Table" });
  return { ...shell, dialog };
}

/**
 * Types a table's name into the dialog's field and asks for the path.
 *
 * @param shell - The shell and the dialog.
 * @param name - The table's dotted name.
 */
async function ask(
  shell: RenderedShell & { readonly dialog: HTMLElement },
  name: string,
): Promise<void> {
  await shell.user.type(within(shell.dialog).getByRole("combobox", { name: "Table" }), name);
  // Escape closes the suggestions only, as a person would before pressing the button.
  await shell.user.keyboard("{Escape}");
  await shell.user.click(within(shell.dialog).getByRole("button", { name: "Show the path" }));
}

/**
 * The paths the server answers with, each through the dimension of stores to that of regions.
 *
 * @param count - How many paths.
 * @param overrides - The other fields that differ.
 * @returns The answer.
 */
function manyPaths(count: number, overrides: Partial<JoinPathsOut> = {}): JoinPathsOut {
  return joinPaths({
    // Each path follows references of its own, as two paths of one answer always do.
    paths: Array.from({ length: count }, (_, index) => ({
      steps: [
        joinStep({ reference: `${joinStep().reference}-${String(index)}` }),
        { ...TO_REGION, reference: `${TO_REGION.reference}-${String(index)}` },
      ],
    })),
    ...overrides,
  });
}

/**
 * The requests the dialog sent to the join-path route.
 *
 * @param shell - The shell.
 * @returns Their paths with their queries.
 */
function joinRequests(shell: RenderedShell): string[] {
  return shell.server.sent
    .map((request) => request.path)
    .filter((path) => path.startsWith(JOIN_PATH_PATH));
}

describe("JoinPathDialog", () => {
  // The dialog's content loads on demand, and its first load transforms the name picker and its
  // suggestions: longer than a `findBy` waits under coverage. Loaded here, each test still opens
  // it through the dialog's `lazy`.
  beforeAll(async () => {
    await import("./JoinPathBody");
  });

  it("shows the first shortest path open with its steps and join columns", async () => {
    const shell = await openDialog({ status: 200, body: manyPaths(1) });
    await ask(shell, "gold.dim_region");

    const first = await within(shell.dialog).findByRole("list", { name: "Path 1" });
    const steps = within(first).getAllByRole("listitem");
    expect(steps).toHaveLength(2);
    expect(steps[0]).toHaveTextContent(
      "gold.sales.fact_sales · store_id = gold.dim_store · store_id",
    );
    expect(steps[1]).toHaveTextContent(
      "gold.dim_store · region_id, country = gold.dim_region · region_id, country",
    );
    expect(
      within(steps[1] as HTMLElement).getByRole("link", { name: "gold.dim_region" }),
    ).toHaveAttribute("href", "/catalog/prod/gold/dim_region");
    expect(within(shell.dialog).getByText("The shortest path: 2 steps")).toBeVisible();
    expect(within(shell.dialog).queryByText(/other path/)).toBeNull();
    expect(joinRequests(shell)).toEqual([
      `${JOIN_PATH_PATH}?from=table%3A${TABLE.uuid}&to=gold.dim_region`,
    ]);
  });

  it("folds the other paths of the same length below the first", async () => {
    const shell = await openDialog({ status: 200, body: manyPaths(3) });
    await ask(shell, "gold.dim_region");

    const summary = await within(shell.dialog).findByText("2 other paths of the same length");
    const fold = summary.closest("details") as HTMLDetailsElement;
    expect(fold.open).toBe(false);
    expect(within(fold).getByRole("list", { name: "Path 2", hidden: true })).toBeInTheDocument();
    expect(within(fold).getByRole("list", { name: "Path 3", hidden: true })).toBeInTheDocument();
    expect(within(fold).queryByRole("list", { name: "Path 1", hidden: true })).toBeNull();

    await shell.user.click(summary);
    expect(fold.open).toBe(true);
  });

  it("marks a step where rows fan out, in words", async () => {
    const back = joinStep({
      reference: "reference:2a3b4c5d-6e7f-4a8b-9c0d-1e2f3a4b5c01",
      from_table: TO_REGION.from_table,
      from_name: "gold.dim_store",
      to_name: "gold.sales.fact_returns",
      direction: "one_to_many",
      fans_out: true,
    });
    const shell = await openDialog({
      status: 200,
      body: joinPaths({ paths: [{ steps: [joinStep(), back] }] }),
    });
    await ask(shell, "gold.sales.fact_returns");

    const first = await within(shell.dialog).findByRole("list", { name: "Path 1" });
    const [plain, fanning] = within(first).getAllByRole("listitem") as [HTMLElement, HTMLElement];
    expect(fanning).toHaveTextContent(
      "rows fan out: one row of gold.dim_store meets many of gold.sales.fact_returns",
    );
    expect(fanning.querySelector(".status-glyph-warning")).not.toBeNull();
    expect(plain).not.toHaveTextContent("fan out");
    expect(plain.querySelector(".status-glyph")).toBeNull();
  });

  it("says when more paths of that length exist", async () => {
    const shell = await openDialog({ status: 200, body: manyPaths(10, { more_paths: true }) });
    await ask(shell, "gold.dim_region");

    expect(
      await within(shell.dialog).findByText(
        "More paths of the same length exist; the first 10 are shown.",
      ),
    ).toBeVisible();
    expect(within(shell.dialog).getByText("9 other paths of the same length")).toBeVisible();
  });

  it("says so in one sentence when there is no path", async () => {
    const shell = await openDialog({
      status: 200,
      body: joinPaths({ paths: [], reason: "No declared path joins these tables." }),
    });
    await ask(shell, "gold.dim_region");

    expect(
      await within(shell.dialog).findByText(
        "No declared path joins this table to gold.dim_region that you may see.",
      ),
    ).toBeVisible();
    expect(within(shell.dialog).queryByText(/No declared path joins these tables/)).toBeNull();
    expect(within(shell.dialog).queryByRole("list")).toBeNull();
  });

  it("refuses this table itself beside the field without asking the server", async () => {
    const shell = await openDialog();
    await ask(shell, "gold.sales.fact_sales");

    const field = within(shell.dialog).getByRole("combobox", { name: "Table" });
    expect(
      await within(shell.dialog).findByText("That is this table. Name another one."),
    ).toBeVisible();
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(joinRequests(shell)).toEqual([]);

    // Typing again takes the refusal away.
    await shell.user.type(field, "x");
    expect(within(shell.dialog).queryByText("That is this table. Name another one.")).toBeNull();
  });

  it("shows the server's refusal beside the field for a name that is no table", async () => {
    const shell = await openDialog({
      status: 404,
      body: { detail: "No table gold.nothing that you may see in prod." },
    });
    await ask(shell, "gold.nothing");

    expect(
      await within(shell.dialog).findByText("No table gold.nothing that you may see in prod."),
    ).toBeVisible();
    expect(within(shell.dialog).getByRole("combobox", { name: "Table" })).toHaveAttribute(
      "aria-invalid",
      "true",
    );
    expect(within(shell.dialog).queryByRole("list")).toBeNull();
  });

  it("shows a walk past its time as an error under the field, and Show the path asks again", async () => {
    let calls = 0;
    const shell = await openDialog(() => {
      calls += 1;
      return calls === 1
        ? { status: 503, body: { detail: "The walk ran past its time." } }
        : { status: 200, body: joinPaths() };
    });
    await ask(shell, "gold.dim_store");

    const alert = await within(shell.dialog).findByRole("alert");
    expect(alert).toHaveTextContent(
      "The path could not be read: The walk ran past its time. Press Show the path to try again.",
    );
    expect(alert.querySelector(".status-glyph-failed")).not.toBeNull();
    const field = within(shell.dialog).getByRole("combobox", { name: "Table" });
    expect(field).not.toHaveAttribute("aria-invalid");
    expect(within(shell.dialog).queryByRole("list")).toBeNull();

    await shell.user.click(within(shell.dialog).getByRole("button", { name: "Show the path" }));

    expect(await within(shell.dialog).findByRole("list", { name: "Path 1" })).toBeVisible();
    expect(within(shell.dialog).queryByRole("alert")).toBeNull();
    expect(joinRequests(shell)).toHaveLength(2);
  });

  it("shows a server it cannot reach as an error under the field, not a refusal of the name", async () => {
    const shell = await openDialog(() => {
      throw new TypeError("Failed to fetch");
    });
    await ask(shell, "gold.dim_store");

    expect(await within(shell.dialog).findByRole("alert")).toHaveTextContent(
      "The path could not be read: Lakana could not be reached.",
    );
    expect(within(shell.dialog).getByRole("combobox", { name: "Table" })).not.toHaveAttribute(
      "aria-invalid",
    );
    expect(within(shell.dialog).queryByRole("list")).toBeNull();
  });

  it("sends nothing more while the path is being read", async () => {
    let answer: (value: FakeAnswer) => void = () => undefined;
    const shell = await openDialog(
      () =>
        new Promise<FakeAnswer>((resolve) => {
          answer = resolve;
        }),
    );
    await ask(shell, "gold.dim_store");
    await waitFor(() => {
      expect(joinRequests(shell)).toHaveLength(1);
    });

    // A second submit of the form itself, past the pending button.
    fireEvent.submit(shell.dialog.querySelector("form") as HTMLFormElement);
    answer({ status: 200, body: joinPaths() });

    expect(await within(shell.dialog).findByRole("list", { name: "Path 1" })).toBeVisible();
    expect(joinRequests(shell)).toHaveLength(1);
  });

  it("suggests the tables of the environment and says when none has the name", async () => {
    const shell = await openDialog(undefined, {
      "GET /api/v1/tables": { status: 200, body: { items: [], next_cursor: null, capped: false } },
    });

    await shell.user.type(
      within(shell.dialog).getByRole("combobox", { name: "Table" }),
      "gold.nothing",
    );

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(
        "No table named “gold.nothing” that you may read in prod.",
      );
    });
    expect(screen.queryAllByRole("option")).toEqual([]);
    expect(
      shell.server.sent.some(
        (request) =>
          request.path.startsWith("/api/v1/tables?environment=prod") &&
          request.path.includes("name=nothing"),
      ),
    ).toBe(true);
  });

  it("closes with Close or its × and gives the focus back to the button", async () => {
    const shell = await openDialog();

    await shell.user.click(within(shell.dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    await shell.user.click(screen.getByRole("button", { name: "How does this join to…" }));
    const again = await screen.findByRole("dialog");
    await shell.user.click(within(again).getByRole("button", { name: "Close dialog" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    // React Aria gives the focus back once the overlay has gone.
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "How does this join to…" })).toHaveFocus();
    });
  });
});
