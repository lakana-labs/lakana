import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18next from "i18next";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { TaskRunOut } from "../api/jobs";
import { fakeServer } from "../test/server";
import { definitionFile, TABLE_PATH } from "../test/table";
import { aFailure, aJobRun, aTask, JOB_RUN_ID } from "../test/jobs";
import { TaskRow } from "./TaskRow";

/**
 * Renders the task's rows in a table, as the run's tasks list shows them.
 *
 * @param task - The task.
 * @returns The table.
 */
function renderTask(task: TaskRunOut): HTMLElement {
  fakeServer();
  render(
    <MemoryRouter>
      <table>
        <tbody>
          <TaskRow environment="prod" run={aJobRun({ tasks: [task] })} task={task} />
        </tbody>
      </table>
    </MemoryRouter>,
  );
  return screen.getByRole("table");
}

/**
 * The second line of the task, with its controls.
 *
 * @returns The row.
 */
function secondLine(): HTMLElement {
  const second = screen.getAllByRole("row")[1];
  if (second === undefined) {
    throw new Error("the task has no second line");
  }
  return second;
}

const FAILED = aTask({
  asset: "gold.sales",
  status: "failed",
  failure: aFailure("build_failed"),
});

describe("TaskRow", () => {
  it("a failed task shows its failure with Log, Show source and Open table", () => {
    const table = renderTask(FAILED);

    expect(within(table).getAllByRole("row")).toHaveLength(2);
    const line = within(secondLine());
    expect(secondLine()).toHaveTextContent("Cause: The task failed with build_failed.");
    expect(line.getByRole("link", { name: "Log gold.sales" })).toHaveAttribute(
      "href",
      `/jobs/prod/runs/${JOB_RUN_ID}/tasks/gold.sales`,
    );
    // A button among buttons, not a link-button: it stands beside Log and Open table.
    expect(line.getByRole("button", { name: "Show source gold.sales" })).toHaveClass("button");
    expect(line.getByRole("link", { name: "Open table gold.sales" })).toHaveAttribute(
      "href",
      "/catalog/prod/gold/sales",
    );
  });

  it("keeps a task's name on one line, to be cut with an ellipsis rather than broken (#782)", () => {
    const table = renderTask(FAILED);

    const name = within(table).getByRole("link", { name: "gold.sales" });
    expect(name).toHaveClass("row-name");
    expect(name.querySelectorAll("wbr")).toHaveLength(0);
  });

  it("names each control by its task, so a list of them is not Log, Log, Log", () => {
    renderTask(FAILED);

    const line = within(secondLine());
    expect(line.getByRole("link", { name: "Log gold.sales" })).toHaveTextContent("Log");
    expect(line.getByRole("link", { name: "Open table gold.sales" })).toBeInTheDocument();
    expect(line.getByRole("button", { name: "Show source gold.sales" })).toBeInTheDocument();
  });

  it("a task that only checks a table has no Show source", () => {
    renderTask({ ...FAILED, kind: "source_check" });

    expect(screen.queryByRole("button", { name: "Show source gold.sales" })).toBeNull();
    expect(screen.getByRole("link", { name: "Open table gold.sales" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Log gold.sales" })).toBeInTheDocument();
  });

  it("a skipped task says upstream failed from the servers cause", () => {
    renderTask(
      aTask({
        asset: "gold.ranking",
        status: "upstream_failed",
        started_at: null,
        finished_at: null,
        rows_written: null,
        failure: {
          code: "upstream_failed",
          cause: "gold.sales did not succeed.",
          next_step: "Fix gold.sales, then resume the run.",
        },
      }),
    );

    expect(secondLine()).toHaveTextContent(
      "upstream_failed (opens in a new tab) · Cause: gold.sales did not succeed. Next step: Fix gold.sales, then resume the run.",
    );
    expect(within(secondLine()).queryByRole("link", { name: "Log gold.sales" })).toBeNull();
  });

  it("a pending task shows why it waits", () => {
    renderTask(
      aTask({
        status: "pending",
        started_at: null,
        finished_at: null,
        rows_written: null,
        waiting_for: { code: "upstream", message: "It waits for silver.‮orders." },
      }),
    );

    expect(screen.getAllByRole("row")).toHaveLength(1);
    expect(screen.getByRole("row")).toHaveTextContent("It waits for silver.U+202Eorders.");
  });

  it("a succeeded task has one line", () => {
    renderTask(aTask());

    expect(screen.getAllByRole("row")).toHaveLength(1);
  });

  it("a failed check offers Show rows of that check", () => {
    renderTask({
      ...FAILED,
      failure: aFailure("check_blocked"),
      checks: [
        { name: "gold.sales/no_nulls", table: "gold.sales", outcome: "failed", failing_rows: 3 },
        { name: "gold.sales/unique", table: "gold.sales", outcome: "passed", failing_rows: 0 },
      ],
    });

    expect(screen.getAllByRole("button", { name: /Show rows of/ })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Show rows of gold.sales/no_nulls" })).toBeVisible();
  });

  it("offers no Open table for an asset that is not a dotted table", () => {
    renderTask({ ...FAILED, asset: "orders" });

    expect(screen.queryByRole("link", { name: /^Open table/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Show source/ })).toBeNull();
    expect(screen.getByRole("link", { name: "Log orders" })).toBeInTheDocument();
  });

  it("reads a task's source once while its dialog is open, through re-renders and a language switch", async () => {
    const filePath = `${TABLE_PATH}/definition/file`;
    const server = fakeServer({ [`GET ${filePath}`]: { status: 200, body: definitionFile() } });
    const task = aTask({
      asset: "gold.sales.fact_sales",
      status: "failed",
      failure: aFailure("build_failed"),
    });
    const run = aJobRun({ tasks: [task] });
    const row = (
      <MemoryRouter>
        <table>
          <tbody>
            <TaskRow environment="prod" run={run} task={task} />
          </tbody>
        </table>
      </MemoryRouter>
    );
    const { rerender } = render(row);
    // jsdom has no scrollIntoView, which the file's marked line asks for.
    Element.prototype.scrollIntoView = vi.fn();
    try {
      await userEvent.click(
        screen.getByRole("button", { name: "Show source gold.sales.fact_sales" }),
      );
      const dialog = await screen.findByRole("dialog");
      await within(dialog).findByRole("region", { name: "The file's text" });

      rerender(row);
      try {
        await act(async () => {
          await i18next.changeLanguage("en-GB");
        });
      } finally {
        await act(async () => {
          await i18next.changeLanguage("en");
        });
      }

      expect(
        await within(dialog).findByRole("region", { name: "The file's text" }),
      ).toBeInTheDocument();
      expect(server.sent.filter((request) => request.path === filePath)).toHaveLength(1);
    } finally {
      Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    }
  });
});
