import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { StatusWorkerOut } from "../api";
import { initI18n } from "../i18n/i18n";
import { StatusCaches } from "./StatusCaches";

initI18n();

/** A worker as the server lists it, without caches. */
const WORKER: StatusWorkerOut = {
  id: "w-1",
  host: "worker-1.internal",
  version: "0.23.0",
  started_at: "2026-11-18T07:00:00Z",
  heartbeat_at: "2026-11-18T09:00:00Z",
  status: "alive",
  takes: "all",
  query_run_id: null,
  deploy_run_id: null,
  task_run_id: null,
  memory: null,
  replaced: false,
};

/** The caches of a worker, with a figure of its own for each. */
const CACHES = {
  environments_bytes: 3_100_000_000,
  packages_bytes: 2_400_000_000,
  tasks_bytes: 570_000_000,
  complete: true,
  measured_at: "2026-11-18T08:30:00Z",
  packages_limit_bytes: 10_700_000_000,
};

/**
 * Renders the caches of some workers and returns the rows.
 *
 * @param workers - The workers.
 * @returns The body rows of the list.
 */
function rowsOf(workers: readonly StatusWorkerOut[]): HTMLTableRowElement[] {
  render(<StatusCaches workers={workers} />);
  const region = screen.getByRole("region", { name: "Caches of the workers" });
  return within(region)
    .getAllByRole("row")
    .slice(1)
    .map((row) => row as HTMLTableRowElement);
}

describe("StatusCaches", () => {
  it("shows each worker's three caches", () => {
    const rows = rowsOf([
      { ...WORKER, caches: CACHES },
      {
        ...WORKER,
        id: "w-2",
        host: "worker-0.internal",
        status: "lost",
        caches: {
          ...CACHES,
          environments_bytes: 4_200_000,
          tasks_bytes: 880_000,
          measured_at: "2026-11-17T08:30:00Z",
        },
      },
    ]);

    expect(screen.getByRole("heading", { level: 3, name: "Caches" })).toBeInTheDocument();
    expect(screen.getByRole("table")).toHaveClass("list-static");
    expect(rows.map((row) => row.cells[0]?.textContent)).toEqual([
      "worker-0.internal lost",
      "worker-1.internal",
    ]);
    expect(rows.map((row) => row.cells[1]?.textContent)).toEqual(["4.2 MB", "3.1 GB"]);
    expect(rows.map((row) => row.cells[3]?.textContent)).toEqual(["880 kB", "570 MB"]);
    expect(rows[1]?.cells[4]?.textContent).toMatch(/2026/);
    expect(
      screen.getByText(
        "Workers that share a cache volume show the same figures, so they are not added up.",
      ),
    ).toBeInTheDocument();
  });

  it("shows the package cache against its limit", () => {
    const rows = rowsOf([{ ...WORKER, caches: CACHES }]);

    expect(rows[0]?.cells[2]).toHaveTextContent("2.4 GB of 10.7 GB");
  });

  it("says the package cache is never trimmed when the limit is 0", () => {
    const rows = rowsOf([{ ...WORKER, caches: { ...CACHES, packages_limit_bytes: 0 } }]);

    expect(rows[0]?.cells[2]).toHaveTextContent("2.4 GB, never trimmed");
  });

  it("shows only the size for a worker that does not report the limit", () => {
    const rows = rowsOf([
      { ...WORKER, caches: { ...CACHES, packages_limit_bytes: null } },
      {
        ...WORKER,
        id: "w-2",
        host: "worker-2.internal",
        caches: {
          environments_bytes: CACHES.environments_bytes,
          packages_bytes: 1_900_000_000,
          tasks_bytes: CACHES.tasks_bytes,
          complete: true,
          measured_at: CACHES.measured_at,
        },
      },
    ]);

    expect(rows[0]?.cells[2]?.textContent).toBe("2.4 GB");
    expect(rows[1]?.cells[2]?.textContent).toBe("1.9 GB");
  });

  it("says at least for a measurement cut short", () => {
    const rows = rowsOf([{ ...WORKER, caches: { ...CACHES, complete: false } }]);

    expect(rows[0]?.cells[1]).toHaveTextContent("at least 3.1 GB");
    expect(rows[0]?.cells[2]).toHaveTextContent("at least 2.4 GB of 10.7 GB");
    expect(rows[0]?.cells[3]).toHaveTextContent("at least 570 MB");
  });

  it("says Not measured yet for a worker without figures", () => {
    const rows = rowsOf([
      { ...WORKER, caches: null },
      { ...WORKER, id: "w-2", host: "worker-2.internal" },
    ]);

    for (const row of rows) {
      expect(row.cells[1]?.textContent).toBe("—");
      expect(row.cells[2]?.textContent).toBe("—");
      expect(row.cells[3]?.textContent).toBe("—");
      expect(row.cells[4]?.textContent).toBe("Not measured yet");
    }
  });

  it("tells a lost worker from the one that replaced it on the same host", () => {
    const rows = rowsOf([
      { ...WORKER, caches: CACHES },
      { ...WORKER, id: "w-0", status: "lost", replaced: true, caches: null },
    ]);

    expect(rows.map((row) => row.cells[0]?.textContent)).toEqual([
      "worker-1.internal lost, replaced",
      "worker-1.internal",
    ]);
    const host = rows[0]?.cells[0] as HTMLTableCellElement;
    const state = within(host).getByText("lost, replaced");
    expect(state).toHaveClass("status-word");
    expect(state.querySelector("svg")).not.toBeNull();
    expect(rows[1]?.cells[0]?.querySelector(".status-word")).toBeNull();
  });

  it("keeps its own scrolling region, not the workers' list's width", () => {
    rowsOf([{ ...WORKER, caches: CACHES }]);

    const region = screen.getByRole("region", { name: "Caches of the workers" });
    expect(region).toHaveClass("status-caches");
    expect(region).not.toHaveClass("status-workers");
  });

  it("shows nothing when no worker is registered", () => {
    render(<StatusCaches workers={[]} />);

    expect(screen.queryByRole("heading", { name: "Caches" })).not.toBeInTheDocument();
  });
});
