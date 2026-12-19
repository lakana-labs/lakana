import { cleanup, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { HealthSignalOut } from "../../api/table";
import { renderShell } from "../../test/render";
import type { FakeRoute } from "../../test/server";
import {
  DRIFT_SIGNAL,
  health,
  listedProfile,
  PROFILE_LIST,
  PROFILES_PATH,
  TABLE_PATH,
  tableProfile,
} from "../../test/table";

/** The Health tab with the profile of `amount` open. */
const PAGE = "/catalog/prod/gold.sales/fact_sales/health?profile=amount";

/** The dialog's name. */
const TITLE = "Profile of amount";

/** Each snapshot's profile, by snapshot: `amount`'s median differs in each. */
const PROFILES: Readonly<Record<string, FakeRoute>> = {
  [`GET ${PROFILES_PATH}/4823`]: { status: 200, body: tableProfile("4823", 42.1) },
  [`GET ${PROFILES_PATH}/4822`]: { status: 200, body: tableProfile("4822", 18.5) },
  [`GET ${PROFILES_PATH}/4821`]: {
    status: 200,
    body: tableProfile("4821", 17.25, { sampled: 500 }),
  },
};

/**
 * Opens the dialog over a Health tab with the drift signal of `amount`.
 *
 * @param routes - The routes that differ from the profiles above.
 * @param signal - The drift signal the tab shows.
 * @returns The dialog, the fake server, the router and the user.
 */
async function dialogWith(
  routes: Record<string, FakeRoute> = {},
  signal: HealthSignalOut = DRIFT_SIGNAL,
) {
  const shell = renderShell(PAGE, {
    routes: {
      [`GET ${TABLE_PATH}/health`]: { status: 200, body: health({ signals: [signal] }) },
      [`GET ${PROFILES_PATH}`]: { status: 200, body: PROFILE_LIST },
      ...PROFILES,
      ...routes,
    },
  });
  const dialog = await screen.findByRole("dialog", { name: TITLE });
  return { ...shell, dialog };
}

/**
 * The cells of a table's rows, as text; a time as its relative words.
 *
 * @param table - The table.
 * @returns One array of cell texts per body row.
 */
function rows(table: HTMLElement): string[][] {
  return [...table.querySelectorAll("tbody tr")].map((row) =>
    [...row.querySelectorAll("td, th")].map(
      (cell) => cell.querySelector("time")?.textContent ?? cell.textContent,
    ),
  );
}

/**
 * The section of the dialog under a heading.
 *
 * @param dialog - The dialog.
 * @param name - The heading's text.
 * @returns The section.
 */
async function part(dialog: HTMLElement, name: string | RegExp): Promise<HTMLElement> {
  const heading = await within(dialog).findByRole("heading", { level: 3, name });
  return heading.closest("section") as HTMLElement;
}

/**
 * The median of `amount` a section shows: its p50.
 *
 * @param section - The section.
 * @returns The value.
 */
function median(section: HTMLElement): string | undefined {
  return rows(within(section).getByRole("table", { name: "Deciles" })).find(
    ([name]) => name === "p50",
  )?.[1];
}

/**
 * The paths of the profiles read.
 *
 * @param sent - The requests.
 * @returns Their paths.
 */
function profilePaths(sent: readonly { readonly path: string }[]): string[] {
  return sent.map((request) => request.path).filter((path) => path.startsWith(PROFILES_PATH));
}

describe("ProfileDialog", () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: Date.parse("2026-11-13T09:30:00Z"), toFake: ["Date"] });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows the judged snapshot's profile beside its reference, and the profiled snapshots", async () => {
    const { dialog, server } = await dialogWith();

    const judged = await part(dialog, "Snapshot 4823");
    await waitFor(() => {
      expect(median(judged)).toBe("42.1");
    });
    const reference = await part(dialog, "Reference: snapshot 4822");
    await waitFor(() => {
      expect(median(reference)).toBe("18.5");
    });
    const snapshots = await part(dialog, "Profiled snapshots");
    expect(rows(snapshots)).toEqual([
      ["4823", "1 day ago", "1,200", "Shown"],
      ["4822", "2 days ago", "1,100", "Reference"],
      ["4821", "3 days ago", "980", ""],
    ]);
    expect(profilePaths(server.sent).sort()).toEqual([
      `${PROFILES_PATH}/4822`,
      `${PROFILES_PATH}/4823`,
      `${PROFILES_PATH}?limit=50`,
    ]);
  });

  it("shows the reference beside the judged snapshot when the list holds it on a later page", async () => {
    const { dialog } = await dialogWith({
      [`GET ${PROFILES_PATH}`]: (request) => ({
        status: 200,
        body: request.path.includes("cursor=")
          ? { items: [listedProfile("4822")], next_cursor: null }
          : { items: [listedProfile("4823"), listedProfile("4821")], next_cursor: "page-2" },
      }),
    });

    const reference = await part(dialog, "Reference: snapshot 4822");
    await waitFor(() => {
      expect(median(reference)).toBe("18.5");
    });
  });

  it("stands the listed reference profile beside the judged one when the signal names none", async () => {
    const { dialog } = await dialogWith(
      {
        [`GET ${PROFILES_PATH}`]: {
          status: 200,
          body: {
            items: [listedProfile("4823"), listedProfile("4822", { reference: true })],
            next_cursor: null,
          },
        },
      },
      { ...DRIFT_SIGNAL, band: null },
    );

    const reference = await part(dialog, "Reference: snapshot 4822");
    await waitFor(() => {
      expect(median(reference)).toBe("18.5");
    });
  });

  it("shows another snapshot's profile when it is picked", async () => {
    const { dialog, user } = await dialogWith();
    const snapshots = await part(dialog, "Profiled snapshots");

    await user.click(within(snapshots).getByRole("button", { name: "4821" }));

    const picked = await part(dialog, "Snapshot 4821");
    await waitFor(() => {
      expect(median(picked)).toBe("17.25");
    });
    expect(within(picked).getByText("Values from a sample of 500 rows.")).toBeVisible();
    // The reference is the judged snapshot's: it does not stand beside another one.
    expect(within(dialog).queryByRole("heading", { name: /^Reference/ })).toBeNull();
    expect(within(snapshots).getByRole("button", { name: "4821" })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(rows(snapshots).map((row) => row[3])).toEqual(["", "Reference", "Shown"]);

    await user.click(within(snapshots).getByRole("button", { name: "4823" }));

    await part(dialog, "Snapshot 4823");
    await part(dialog, "Reference: snapshot 4822");
  });

  it("marks the reference profile", async () => {
    const { dialog } = await dialogWith(
      {
        [`GET ${PROFILES_PATH}`]: {
          status: 200,
          body: {
            items: [
              listedProfile("4823"),
              listedProfile("4790", { reference: true, profiled_at: "2026-10-01T06:06:00Z" }),
            ],
            next_cursor: null,
          },
        },
        [`GET ${PROFILES_PATH}/4790`]: { status: 200, body: tableProfile("4790", 20) },
      },
      {
        ...DRIFT_SIGNAL,
        band: {
          ...DRIFT_SIGNAL.band,
          reference: "2026-10-01T00:00:00Z",
          reference_snapshot_id: "4790",
        },
      },
    );

    await part(dialog, "Reference: snapshot 4790");
    const snapshots = await part(dialog, "Profiled snapshots");
    expect(rows(snapshots).map((row) => [row[0], row[3]])).toEqual([
      ["4823", "Shown"],
      ["4790", "Reference"],
    ]);
  });

  it("finds a snapshot by its whole id, past what a number holds", async () => {
    const big = "4589123456789012345";
    const older = "4589123456789012001";
    const { dialog } = await dialogWith(
      {
        [`GET ${PROFILES_PATH}`]: {
          status: 200,
          blob: new Blob(
            [
              `{"items":[{"snapshot_id":${big},"profiled_at":"2026-11-12T06:06:00Z","rows":1200,"sampled":null,"reference":false,"columns":null},{"snapshot_id":${older},"profiled_at":"2026-11-11T06:06:00Z","rows":1100,"sampled":null,"reference":false,"columns":null}],"next_cursor":null}`,
            ],
            { type: "application/json" },
          ),
        },
        [`GET ${PROFILES_PATH}/${big}`]: { status: 200, body: tableProfile("0", 42.1) },
        [`GET ${PROFILES_PATH}/${older}`]: { status: 200, body: tableProfile("0", 18.5) },
      },
      {
        ...DRIFT_SIGNAL,
        snapshot_id: big,
        band: { ...DRIFT_SIGNAL.band, reference_snapshot_id: older },
      },
    );

    await waitFor(async () => {
      expect(median(await part(dialog, `Snapshot ${big}`))).toBe("42.1");
    });
    await waitFor(async () => {
      expect(median(await part(dialog, `Reference: snapshot ${older}`))).toBe("18.5");
    });
    const snapshots = await part(dialog, "Profiled snapshots");
    expect(rows(snapshots).map((row) => [row[0], row[3]])).toEqual([
      [big, "Shown"],
      [older, "Reference"],
    ]);
  });

  it("closes with ×, Escape and Close alike", async () => {
    for (const close of ["×", "Escape", "Close"]) {
      const { dialog, router, user } = await dialogWith();
      if (close === "Escape") {
        await user.keyboard("{Escape}");
      } else {
        await user.click(
          within(dialog).getByRole("button", { name: close === "×" ? "Close dialog" : "Close" }),
        );
      }

      await waitFor(() => {
        expect(screen.queryByRole("dialog")).toBeNull();
      });
      expect(router.state.location.search).toBe("");
      await waitFor(() => {
        expect(screen.getByRole("link", { name: "Show profile of amount" })).toHaveFocus();
      });
      cleanup();
    }
  });

  it("says the profile is gone when the snapshot was cut by retention", async () => {
    const { dialog } = await dialogWith({
      [`GET ${PROFILES_PATH}/4823`]: {
        status: 404,
        body: {
          type: "NotFoundError",
          code: "table_profile_not_found",
          detail: "gold.sales.fact_sales has no profile of snapshot 4823 in prod.",
        },
      },
    });

    const judged = await part(dialog, "Snapshot 4823");
    expect(
      await within(judged).findByText(
        "This profile is gone: the retention removed it. Pick another snapshot below.",
      ),
    ).toBeVisible();
    expect(within(judged).queryByRole("button", { name: "Try again" })).toBeNull();
    // Its reference still shows, and so does the list.
    await part(dialog, "Reference: snapshot 4822");
    await part(dialog, "Profiled snapshots");
  });

  it("says the table is gone when a profile's read finds no table", async () => {
    const { dialog } = await dialogWith({
      [`GET ${PROFILES_PATH}/4823`]: {
        status: 404,
        body: {
          type: "NotFoundError",
          code: "table_not_found",
          detail: "There is no table gold.sales.fact_sales in prod.",
        },
      },
    });

    const judged = await part(dialog, "Snapshot 4823");
    expect(
      await within(judged).findByText(
        "The table cannot be found any more: it may have been dropped or renamed since the page opened. Reload the page.",
      ),
    ).toBeVisible();
    expect(within(judged).queryByText(/retention/)).toBeNull();
  });

  it("says when a stored profile cannot be read", async () => {
    const { dialog } = await dialogWith({
      [`GET ${PROFILES_PATH}/4823`]: {
        status: 200,
        body: tableProfile("4823", 42.1, { rows: null, columns: [] }),
      },
    });

    const judged = await part(dialog, "Snapshot 4823");
    expect(
      await within(judged).findByText("The server cannot read this snapshot's stored profile."),
    ).toBeVisible();
    expect(within(judged).queryByText(/holds no column/)).toBeNull();
  });

  it("says why a profile could not be read, and reads it again with Try again", async () => {
    let calls = 0;
    const { dialog, user } = await dialogWith({
      [`GET ${PROFILES_PATH}/4823`]: () => {
        calls += 1;
        return calls === 1
          ? { status: 503, body: { type: "Unavailable", detail: "The catalog is busy." } }
          : { status: 200, body: tableProfile("4823", 42.1) };
      },
    });
    const judged = await part(dialog, "Snapshot 4823");
    expect(await within(judged).findByRole("alert")).toHaveTextContent("The catalog is busy.");

    await user.click(within(judged).getByRole("button", { name: "Try again" }));

    await waitFor(() => {
      expect(median(judged)).toBe("42.1");
    });
  });

  it("says when a snapshot's profile holds no such column", async () => {
    const { dialog } = await dialogWith({
      [`GET ${PROFILES_PATH}/4823`]: {
        status: 200,
        body: tableProfile("4823", 42.1, { columns: [] }),
      },
    });

    const judged = await part(dialog, "Snapshot 4823");
    expect(
      await within(judged).findByText("This snapshot's profile holds no column amount."),
    ).toBeVisible();
  });

  it("says when the table has no profile yet", async () => {
    const { dialog } = await dialogWith({
      [`GET ${PROFILES_PATH}`]: { status: 200, body: { items: [], next_cursor: null } },
    });

    expect(await within(dialog).findByText("The table has no profile yet.")).toBeVisible();
    expect(within(dialog).queryByRole("heading", { level: 3 })).toBeNull();
  });

  it("lists a profile without a snapshot, which cannot be picked", async () => {
    const { dialog } = await dialogWith(
      {
        [`GET ${PROFILES_PATH}`]: {
          status: 200,
          body: { items: [listedProfile(null, { rows: null })], next_cursor: null },
        },
      },
      { ...DRIFT_SIGNAL, snapshot_id: null, band: null },
    );

    const snapshots = await part(dialog, "Profiled snapshots");
    expect(rows(snapshots)).toEqual([["No snapshot", "1 day ago", "Unreadable", ""]]);
    expect(within(snapshots).queryByRole("button")).toBeNull();
    expect(within(dialog).queryByRole("heading", { name: /^Snapshot/ })).toBeNull();
  });

  it("shows the newest profile when the signal names no snapshot", async () => {
    const { dialog } = await dialogWith({}, { ...DRIFT_SIGNAL, snapshot_id: null, band: null });

    await part(dialog, "Snapshot 4823");
    expect(within(dialog).queryByRole("heading", { name: /^Reference/ })).toBeNull();
  });

  it("reads the next page of snapshots with Show more", async () => {
    const { dialog, server, user } = await dialogWith({
      [`GET ${PROFILES_PATH}`]: (request) => ({
        status: 200,
        body: request.path.includes("cursor=")
          ? { items: [listedProfile("4700")], next_cursor: null }
          : { ...PROFILE_LIST, next_cursor: "page-2" },
      }),
    });
    const snapshots = await part(dialog, "Profiled snapshots");

    await user.click(within(snapshots).getByRole("button", { name: "Show more" }));

    const fourth = await within(snapshots).findByRole("button", { name: "4700" });
    await waitFor(() => {
      expect(fourth).toHaveFocus();
    });
    expect(profilePaths(server.sent)).toContain(`${PROFILES_PATH}?limit=50&cursor=page-2`);
    expect(within(snapshots).queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("says why a later page could not be read, and reads it again with Try again", async () => {
    let later = 0;
    const { dialog, user } = await dialogWith({
      [`GET ${PROFILES_PATH}`]: (request) => {
        if (!request.path.includes("cursor=")) {
          return { status: 200, body: { ...PROFILE_LIST, next_cursor: "page-2" } };
        }
        later += 1;
        return later === 1
          ? { status: 503, body: { type: "Unavailable", detail: "The catalog is busy." } }
          : { status: 200, body: { items: [listedProfile("4700")], next_cursor: null } };
      },
    });
    const snapshots = await part(dialog, "Profiled snapshots");

    await user.click(within(snapshots).getByRole("button", { name: "Show more" }));
    expect(await within(snapshots).findByRole("alert")).toHaveTextContent("The catalog is busy.");
    await user.click(within(snapshots).getByRole("button", { name: "Try again" }));

    expect(await within(snapshots).findByRole("button", { name: "4700" })).toBeVisible();
  });

  it("says why the snapshots could not be read, and reads them again with Try again", async () => {
    let calls = 0;
    const { dialog, user } = await dialogWith({
      [`GET ${PROFILES_PATH}`]: () => {
        calls += 1;
        return calls === 1
          ? { status: 503, body: { type: "Unavailable", detail: "The catalog is busy." } }
          : { status: 200, body: PROFILE_LIST };
      },
    });
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The catalog is busy.");

    await user.click(within(dialog).getByRole("button", { name: "Try again" }));

    await part(dialog, "Snapshot 4823");
  });

  it("says that it reads until the snapshots arrive", async () => {
    const { dialog } = await dialogWith({
      [`GET ${PROFILES_PATH}`]: () => new Promise(() => undefined),
    });

    expect(within(dialog).getByText("Reading the profiles…")).toHaveAttribute("role", "status");
  });
});
