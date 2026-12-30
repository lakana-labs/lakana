import { act, screen, waitFor, within } from "@testing-library/react";
import i18next from "i18next";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { ProjectVersionOut } from "../api/projectVersions";
import { aProjectVersion, aVersionAsset, aVersionCheck } from "../test/jobs";
import {
  preloadVersionChunks,
  renderVersionPage,
  VERSION_API,
  VERSION_PAGE,
  versionReads,
} from "../test/projectVersion";
import { BUSY_ANSWER, BUSY_WORDS, type FakeAnswer } from "../test/server";

const SQL = "-- grain: one row per sale\nSELECT * FROM silver.sales.orders\n";

/** The version with one asset and one check, their SQL in the answer to a read of one source. */
const WITH_SQL = aProjectVersion({
  manifest: {
    assets: [aVersionAsset({ sql: SQL })],
    checks: [aVersionCheck({ sql: "SELECT * FROM gold.sales.fact_sales WHERE amount <= 0" })],
    package_indexes: [],
  },
});

/**
 * The server's answers: the version without SQL for the page, and `source` for a read of one
 * entry.
 *
 * @param source - What a read with `asset=` or `check=` answers.
 * @returns The route.
 */
function versionRoute(source: FakeAnswer = { status: 200, body: WITH_SQL }) {
  return {
    [`GET ${VERSION_API}`]: (request: { path: string }): FakeAnswer =>
      request.path.endsWith("?sql=false") ? { status: 200, body: aProjectVersion() } : source,
  };
}

/**
 * The reads of one source, as the server saw them.
 *
 * @param server - The fake server.
 * @param server.sent - What it was sent.
 * @returns The reads with `asset=` or `check=`.
 */
function sourceReads(server: { sent: readonly { path: string }[] }): string[] {
  return versionReads(server).filter((path) => !path.endsWith("?sql=false"));
}

/**
 * Renders the page with the server answering `source` for one entry's read.
 *
 * @param source - What a read of one source answers.
 * @param options - The address and StrictMode.
 * @returns The fake server, the router and a user-event session.
 */
function renderSource(
  source?: FakeAnswer,
  options?: Parameters<typeof renderVersionPage>[1],
): ReturnType<typeof renderVersionPage> {
  return renderVersionPage(versionRoute(source), options);
}

/**
 * Opens the asset's SQL from its row.
 *
 * @param user - The user-event session.
 * @returns The row's link and the dialog.
 */
async function openAsset(user: ReturnType<typeof renderVersionPage>["user"]) {
  const link = await screen.findByRole("link", { name: /^gold\.sales\.fact_sales/u });
  await user.click(link);
  return { link, dialog: await screen.findByRole("dialog") };
}

beforeAll(preloadVersionChunks);

describe("ProjectVersionSource", () => {
  // jsdom lays nothing out and has no scrollIntoView.
  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });
  afterEach(() => {
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  });

  it("reads and shows an asset's SQL when its row is opened, the focus back on the row after Close", async () => {
    const { server, router, user } = renderSource();

    await screen.findByRole("link", { name: /^gold\.sales\.fact_sales/u });
    expect(sourceReads(server)).toEqual([]);
    const { link, dialog } = await openAsset(user);

    expect(dialog).toHaveAccessibleName("SQL of gold.sales.fact_sales");
    const text = await within(dialog).findByRole("region", { name: "The SQL" });
    expect(text).toHaveTextContent("SELECT * FROM silver.sales.orders");
    expect(text.querySelector("mark")).toBeNull();
    expect(dialog).toHaveTextContent("assets/gold/fact_sales.sql");
    expect(dialog).toHaveTextContent("4f9d2a7c81b3e5f60718293a4b5c6d7e8f901234");
    expect(sourceReads(server)).toEqual([`${VERSION_API}?asset=gold.sales.fact_sales`]);

    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(router.state.location.search).toBe("");
    await waitFor(() => {
      expect(screen.getByRole("link", { name: /^gold\.sales\.fact_sales/u })).toHaveFocus();
    });
    expect(link).toBeInTheDocument();
    expect(sourceReads(server)).toHaveLength(1);
  });

  it("reads a check's SQL by its name, with no table to open", async () => {
    const { server, user } = renderSource();

    await user.click(await screen.findByRole("link", { name: /^amount_positive/u }));
    const dialog = await screen.findByRole("dialog");

    expect(dialog).toHaveAccessibleName("SQL of amount_positive");
    expect(await within(dialog).findByRole("region", { name: "The SQL" })).toHaveTextContent(
      "WHERE amount <= 0",
    );
    expect(dialog).toHaveTextContent("checks/fact_sales/amount_positive.sql");
    expect(within(dialog).queryByRole("link", { name: /Open the table/u })).toBeNull();
    expect(sourceReads(server)).toEqual([`${VERSION_API}?check=amount_positive`]);
  });

  it("reads the source once per open", async () => {
    const { server, user } = renderSource(undefined, { strict: true });

    const { dialog } = await openAsset(user);
    await within(dialog).findByRole("region", { name: "The SQL" });

    expect(sourceReads(server)).toEqual([`${VERSION_API}?asset=gold.sales.fact_sales`]);

    // A second open is a second read, once again.
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    const again = await openAsset(user);
    await within(again.dialog).findByRole("region", { name: "The SQL" });
    expect(sourceReads(server)).toHaveLength(2);
  });

  it("reads the source once per open, also when the language changes", async () => {
    const { server, user } = renderSource();
    const { dialog } = await openAsset(user);
    await within(dialog).findByRole("region", { name: "The SQL" });

    try {
      await act(async () => {
        await i18next.changeLanguage("en-GB");
      });
    } finally {
      await act(async () => {
        await i18next.changeLanguage("en");
      });
    }

    expect(await within(dialog).findByRole("region", { name: "The SQL" })).toBeInTheDocument();
    expect(sourceReads(server)).toEqual([`${VERSION_API}?asset=gold.sales.fact_sales`]);
  });

  it("opens from a shared address", async () => {
    const { server, router, user } = renderSource(undefined, {
      path: `${VERSION_PAGE}?asset=gold.sales.fact_sales`,
    });

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("region", { name: "The SQL" })).toBeInTheDocument();
    expect(sourceReads(server)).toEqual([`${VERSION_API}?asset=gold.sales.fact_sales`]);

    await user.click(within(dialog).getByRole("button", { name: "Close dialog" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(router.state.location.pathname).toBe(VERSION_PAGE);
    expect(router.state.location.search).toBe("");
    await waitFor(() => {
      expect(screen.getByRole("link", { name: /^gold\.sales\.fact_sales/u })).toHaveFocus();
    });
  });

  it("says why when the source is withheld by now", async () => {
    const withheld: ProjectVersionOut = aProjectVersion({
      manifest: {
        assets: [
          aVersionAsset({
            content_reason: "restricted",
            content_message: "The file is shown only to people who may read every table.",
          }),
        ],
      },
    });
    const { server } = renderSource(
      { status: 200, body: withheld },
      { path: `${VERSION_PAGE}?asset=gold.sales.fact_sales` },
    );

    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText(
        "Not shown: you may not read every table it uses, or one has a row filter or column mask",
      ),
    ).toBeInTheDocument();
    expect(dialog).toHaveTextContent("The file is shown only to people who may read every table.");
    expect(within(dialog).queryByRole("region", { name: "The SQL" })).toBeNull();
    expect(sourceReads(server)).toHaveLength(1);
  });

  it("shows the server's message for an entry the version does not have", async () => {
    const { server } = renderSource(
      {
        status: 404,
        body: {
          detail: "No asset 'gold.sales.gone' in this project version.",
          code: "not_found",
        },
      },
      { path: `${VERSION_PAGE}?asset=gold.sales.gone` },
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName("SQL of gold.sales.gone");
    expect(
      await within(dialog).findByText("No asset 'gold.sales.gone' in this project version."),
    ).toBeInTheDocument();
    expect(sourceReads(server)).toEqual([`${VERSION_API}?asset=gold.sales.gone`]);
    expect(within(dialog).queryByRole("region", { name: "The SQL" })).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says the server is busy, not that the view could not be recorded", async () => {
    renderSource(BUSY_ANSWER, { path: `${VERSION_PAGE}?asset=gold.sales.fact_sales` });

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(BUSY_WORDS);
    expect(within(dialog).getByRole("button", { name: "Try again" })).toBeVisible();
  });

  it("says the view could not be recorded, with Try again", async () => {
    const { server, user } = renderSource(
      { status: 503, body: { detail: "Audit log unavailable.", code: "audit_unavailable" } },
      { path: `${VERSION_PAGE}?asset=gold.sales.fact_sales` },
    );

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "The view could not be recorded in the audit log, so the SQL is not shown.",
    );
    expect(sourceReads(server)).toHaveLength(1);
    expect(within(dialog).queryByRole("region", { name: "The SQL" })).toBeNull();

    server.route(versionRoute());
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    expect(await within(dialog).findByRole("region", { name: "The SQL" })).toHaveTextContent(
      "SELECT * FROM silver.sales.orders",
    );
    expect(sourceReads(server)).toHaveLength(2);
  });

  it("shows any other failure with Try again", async () => {
    const { server, user } = renderSource(
      { status: 500, body: { detail: "The server failed.", code: "internal_error" } },
      { path: `${VERSION_PAGE}?check=amount_positive` },
    );

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The server failed.");
    server.route(versionRoute({ status: 200, body: null }));
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));

    // An answer without a manifest cannot be read: the same state, in the interface's words.
    await waitFor(() => {
      expect(sourceReads(server)).toHaveLength(2);
    });
    expect(await within(dialog).findByRole("alert")).not.toHaveTextContent("The server failed.");
    expect(within(dialog).getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(within(dialog).queryByRole("region", { name: "The SQL" })).toBeNull();
  });

  it("marks hidden characters in the SQL and shows the note on hidden values", async () => {
    const hidden = aProjectVersion({
      manifest: {
        assets: [
          aVersionAsset({
            sql: "SELECT 'a‮b', '••••' AS token",
            hidden_credentials: 1,
            credential_message:
              "1 value that looks like a credential is shown as ••••; the stored file keeps them as deployed.",
          }),
        ],
      },
    });
    renderSource(
      { status: 200, body: hidden },
      { path: `${VERSION_PAGE}?asset=gold.sales.fact_sales` },
    );

    const dialog = await screen.findByRole("dialog");
    const text = await within(dialog).findByRole("region", { name: "The SQL" });
    expect(text).toHaveTextContent("SELECT 'aU+202Eb', '••••' AS token");
    const note = within(dialog).getByText(/1 value that looks like a credential is shown as/u);
    expect(note).toHaveClass("step-warning");
    expect(note.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("shows no note on hidden values when none is hidden", async () => {
    renderSource(undefined, { path: `${VERSION_PAGE}?asset=gold.sales.fact_sales` });

    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByRole("region", { name: "The SQL" });
    expect(dialog.querySelector(".step-warning")).toBeNull();
  });

  it("shows an entry without a path or SQL as an empty text, and no table for a name without a dot", async () => {
    const bare = aVersionAsset({ table: "orders" });
    Reflect.deleteProperty(bare, "path");
    renderSource(
      { status: 200, body: aProjectVersion({ manifest: { assets: [bare] } }) },
      { path: `${VERSION_PAGE}?asset=orders` },
    );

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("region", { name: "The SQL" })).toHaveTextContent(
      /^1$/u,
    );
    expect(within(dialog).queryByRole("link", { name: /Open the table/u })).toBeNull();
  });

  it("links an asset to its table", async () => {
    renderSource(undefined, { path: `${VERSION_PAGE}?asset=gold.sales.fact_sales` });

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("link", { name: /Open the table/u })).toHaveAttribute(
      "href",
      "/catalog/prod/gold.sales/fact_sales",
    );
  });
});
