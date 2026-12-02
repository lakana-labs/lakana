import { render, screen, within } from "@testing-library/react";
import i18next from "i18next";
import { describe, expect, it } from "vitest";

import type { NotificationOut } from "../api/jobs";
import { aNotification } from "../test/jobs";
import RunNotifications from "./RunNotifications";

const DOCS = "how-to/get-told-when-a-job-fails/#what-a-delivery-can-show";

const when = (iso: string): string =>
  new Intl.DateTimeFormat(i18next.language, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );

/** The failure message of a run, delivered at the second attempt. */
const DELIVERED = aNotification({
  id: "6a7b8c9d-0e1f-4a2b-8c3d-4e5f60718293",
  event: "failed",
  state: "delivered",
  attempts: 2,
  last_result: "the server answered 200",
  created_at: "2026-11-17T01:02:11Z",
  delivered_at: "2026-11-17T01:04:43Z",
});

/** The recovery message of a run, which no worker has taken yet. */
const QUEUED = aNotification({
  id: "7b8c9d0e-1f2a-4b3c-9d4e-5f6071829304",
  event: "recovered",
  state: "pending",
  attempts: 0,
  last_result: null,
  created_at: "2026-11-17T03:12:09Z",
  delivered_at: null,
});

/**
 * Lists the notifications.
 *
 * @param notifications - The run's notifications, oldest first.
 * @returns The table's body rows.
 */
function list(notifications: readonly NotificationOut[]): HTMLElement[] {
  render(
    <>
      <h2 id="notifications">Notifications</h2>
      <RunNotifications notifications={notifications} labelledBy="notifications" />
    </>,
  );
  const table = screen.getByRole("table", { name: "Notifications" });
  expect(table).toHaveClass("list", "list-static");
  expect(screen.getByRole("region", { name: "Notifications" })).toContainElement(table);
  return within(table).getAllByRole("row").slice(1);
}

/**
 * The cells of a row.
 *
 * @param row - The row.
 * @returns Its cells, in order.
 */
const cells = (row: HTMLElement): HTMLElement[] => within(row).getAllByRole("cell");

describe("RunNotifications", () => {
  it("lists each delivery with its event, time and outcome, oldest first", () => {
    const rows = list([DELIVERED, QUEUED]);

    expect(screen.getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "Event",
      "When",
      "Outcome",
      "Why",
    ]);
    expect(rows).toHaveLength(2);
    const [first, second] = rows as [HTMLElement, HTMLElement];
    expect(cells(first).map((cell) => cell.textContent)).toEqual([
      "Run failed",
      when(DELIVERED.delivered_at as string),
      "Delivered",
      "",
    ]);
    expect(within(first).getByText("Delivered").closest(".pill")).toHaveClass("pill-ok");
    expect(cells(second).map((cell) => cell.textContent)).toEqual([
      "Run recovered",
      `queued ${when(QUEUED.created_at)}`,
      "Queued",
      "",
    ]);
    expect(screen.queryByRole("link")).toBeNull();
    expect(document.querySelector(".chevron")).toBeNull();
    expect(screen.getByRole("table")).not.toHaveTextContent(DELIVERED.id);
  });

  it("names each event the server sends", () => {
    const events = ["failed", "recovered", "columns_changed", "health", "test"];
    const rows = list(
      events.map((event, index) =>
        aNotification({
          id: `0e1f2a3b-4c5d-4e6f-8a7b-9c0d1e2f3a4${String(index)}`,
          event,
          delivered_at: `2026-11-17T01:0${String(index)}:13Z`,
        }),
      ),
    );

    expect(rows.map((row) => cells(row)[0]?.textContent)).toEqual([
      "Run failed",
      "Run recovered",
      "Columns changed",
      "Health signal",
      "Test message",
    ]);
  });

  it("gives a failed delivery its reason, marked, and what it means", () => {
    const failed = aNotification({
      id: "8c9d0e1f-2a3b-4c4d-8e5f-60718293a4b5",
      event: "columns_changed",
      state: "failed",
      attempts: 1,
      last_result: "secret `team​-alerts` does not exist in this environment",
      created_at: "2026-11-17T01:05:21Z",
      delivered_at: null,
    });
    const [row] = list([failed]) as [HTMLElement];

    const [, time, outcome, why] = cells(row) as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
    expect(time).toHaveTextContent(`queued ${when(failed.created_at)}`);
    expect(within(outcome).getByText("Failed").closest(".pill")).toHaveClass("pill-bad");
    const reason = within(why).getByText("Last answer:", { exact: false });
    expect(reason).toHaveClass("jobs-delivery-reason");
    expect(reason).toHaveTextContent(
      "Last answer: secret `teamU+200B-alerts` does not exist in this environment",
    );
    expect(within(reason).getByText("U+200B")).toHaveClass("char-mark");
    const link = within(why).getByRole("link", { name: /What this means/ });
    expect(link.getAttribute("href")).toMatch(new RegExp(`${DOCS}$`));
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).toHaveTextContent("(opens in a new tab)");
  });

  it("shows the attempt of a delivery being tried again, with its last result", () => {
    const retrying = aNotification({
      id: "9d0e1f2a-3b4c-4d5e-9f60-718293a4b5c6",
      event: "health",
      state: "pending",
      attempts: 3,
      max_attempts: 5,
      last_result: "the server answered 503",
      created_at: "2026-11-17T01:06:44Z",
      delivered_at: null,
    });
    const [row] = list([retrying]) as [HTMLElement];

    const [, time, outcome, why] = cells(row) as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
    expect(time).toHaveTextContent(`queued ${when(retrying.created_at)}`);
    expect(outcome).toHaveTextContent("Retrying attempt 3 of 5");
    expect(within(outcome).getByText("Retrying").closest(".pill")).toHaveClass("pill-accent");
    expect(why).toHaveTextContent("Last answer: the server answered 503");
    expect(within(why).queryByRole("link")).toBeNull();
  });

  it("says Sending for a first attempt that has no answer yet", () => {
    const sending = aNotification({
      id: "5d6e7f80-91a2-4b3c-8d5e-6f708192a3b4",
      event: "recovered",
      state: "pending",
      attempts: 1,
      max_attempts: 5,
      last_result: null,
      created_at: "2026-11-17T01:06:58Z",
      delivered_at: null,
    });
    const [row] = list([sending]) as [HTMLElement];

    const [, , outcome, why] = cells(row) as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(outcome).toHaveTextContent("Sending attempt 1 of 5");
    expect(outcome).not.toHaveTextContent("Retrying");
    expect(why).toBeEmptyDOMElement();
  });

  it("leaves the time of a delivered message empty when the server sent none", () => {
    const [row] = list([
      aNotification({
        id: "6e7f8091-a2b3-4c4d-9e6f-708192a3b4c5",
        state: "delivered",
        attempts: 1,
        created_at: "2026-11-17T01:07:31Z",
        delivered_at: null,
      }),
    ]) as [HTMLElement];

    const [, time, outcome] = cells(row) as [HTMLElement, HTMLElement, HTMLElement];
    expect(time).toBeEmptyDOMElement();
    expect(outcome).toHaveTextContent("Delivered");
  });

  it("says Failed without a reason when the server has none", () => {
    const lost = aNotification({
      id: "0e1f2a3b-4c5d-4e6f-a071-8293a4b5c6d7",
      event: "failed",
      state: "failed",
      attempts: 0,
      last_result: null,
      created_at: "2026-11-17T01:07:02Z",
      delivered_at: null,
    });
    const [row] = list([lost]) as [HTMLElement];

    const [, , outcome, why] = cells(row) as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(outcome).toHaveTextContent("Failed");
    expect(outcome).not.toHaveTextContent("attempt");
    expect(why).not.toHaveTextContent("Last answer");
    expect(within(why).getByRole("link", { name: /What this means/ })).toBeInTheDocument();
  });

  it("names an event a newer server sends as it is", () => {
    const [row] = list([
      aNotification({
        id: "1f2a3b4c-5d6e-4f70-8182-93a4b5c6d7e8",
        event: "dr‮ift",
        delivered_at: "2026-11-17T01:08:30Z",
      }),
    ]) as [HTMLElement];

    expect(cells(row)[0]).toHaveTextContent("drU+202Eift");
  });
});
