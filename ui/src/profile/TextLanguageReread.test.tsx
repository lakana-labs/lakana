import { act, renderHook, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useCursorPages } from "../catalog/views/useCursorPages";
import { textLanguageSaved } from "../shell/textLanguage";
import { useRecordedRead } from "../shell/useRecordedRead";
import { useResource } from "../shell/useResource";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { renderShell } from "../test/render";
import { whoami } from "../test/server";
import { table, TABLE_PATH, tableRoutes } from "../test/table";

const PAGE = "/catalog/prod/gold.sales/fact_sales";

describe("a saved language of table and column texts", () => {
  it("reads the open table page again, so its texts change without a reload", async () => {
    const { user, server } = renderShell(PAGE, {
      routes: {
        ...tableRoutes(),
        "GET /api/v1/tables/languages": {
          status: 200,
          body: { main_language: "en", languages: ["de", "en"] },
        },
        "PATCH /api/v1/whoami": { status: 200, body: whoami("admin", true) },
      },
    });
    expect(await screen.findByText("Every sale in every store, one row per sale.")).toBeVisible();
    const reads = (): number =>
      server.sent.filter((request) => request.method === "GET" && request.path === TABLE_PATH)
        .length;
    const before = reads();
    server.route({
      [`GET ${TABLE_PATH}`]: {
        status: 200,
        body: table({ description: "Jeder Verkauf in jedem Laden, eine Zeile je Verkauf." }),
      },
    });

    await user.click(screen.getByRole("button", { name: "Signed in as admin" }));
    await user.click(
      await screen.findByRole("menuitem", { name: "Language of table and column texts…" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Language of table and column texts",
    });
    await user.click(await within(dialog).findByRole("radio", { name: /German/ }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText("Jeder Verkauf in jedem Laden, eine Zeile je Verkauf."),
    ).toBeVisible();
    expect(reads()).toBe(before + 1);
    await waitFor(() => {
      expect(screen.getByText("Table and column texts now show in German.")).toBeInTheDocument();
    });
  });

  it("does not read a view's page again while it shows the view's SQL, whose read is audited", async () => {
    const view = table({ kind: "VIEW", sql: "SELECT * FROM gold.sales.fact_sales" });
    const { user, server } = renderShell(PAGE, {
      routes: {
        ...tableRoutes(),
        [`GET ${TABLE_PATH}`]: { status: 200, body: view },
        "GET /api/v1/tables/languages": {
          status: 200,
          body: { main_language: "en", languages: ["de", "en"] },
        },
        "PATCH /api/v1/whoami": { status: 200, body: whoami("admin", true) },
      },
    });
    expect(await screen.findByText("Every sale in every store, one row per sale.")).toBeVisible();
    const reads = (): number =>
      server.sent.filter((request) => request.method === "GET" && request.path === TABLE_PATH)
        .length;
    const before = reads();

    await user.click(screen.getByRole("button", { name: "Signed in as admin" }));
    await user.click(
      await screen.findByRole("menuitem", { name: "Language of table and column texts…" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Language of table and column texts",
    });
    await user.click(await within(dialog).findByRole("radio", { name: /German/ }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.getByText("Table and column texts now show in German.")).toBeInTheDocument();
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(reads()).toBe(before);
  });

  it("reads a view once when it opens after a language was saved", async () => {
    textLanguageSaved();
    const view = table({ kind: "VIEW", sql: "SELECT * FROM gold.sales.fact_sales" });
    const { server } = renderShell(PAGE, {
      routes: { ...tableRoutes(), [`GET ${TABLE_PATH}`]: { status: 200, body: view } },
    });
    expect(await screen.findByText("Every sale in every store, one row per sale.")).toBeVisible();
    await act(async () => {
      await Promise.resolve();
    });
    expect(
      server.sent.filter((request) => request.method === "GET" && request.path === TABLE_PATH),
    ).toHaveLength(1);
  });

  it("reads nothing again when a resource stops following the language", async () => {
    textLanguageSaved();
    const load = vi.fn(() => Promise.resolve("text"));
    const { result, rerender } = renderHook(
      ({ follows }) => useResource(load, { followsTextLanguage: follows }),
      { wrapper: LanguageProvider, initialProps: { follows: true } },
    );
    await waitFor(() => {
      expect(result.current.data).toBe("text");
    });

    rerender({ follows: false });
    act(() => {
      textLanguageSaved();
    });
    expect(load).toHaveBeenCalledTimes(1);

    rerender({ follows: true });
    await waitFor(() => {
      expect(load).toHaveBeenCalledTimes(2);
    });
  });

  it("reads a resource that shows catalog texts again once a language is saved", async () => {
    const load = vi.fn(() => Promise.resolve("text"));
    const { result } = renderHook(() => useResource(load, { followsTextLanguage: true }), {
      wrapper: LanguageProvider,
    });
    await waitFor(() => {
      expect(result.current.data).toBe("text");
    });

    act(() => {
      textLanguageSaved();
    });

    await waitFor(() => {
      expect(load).toHaveBeenCalledTimes(2);
    });
  });

  it("leaves any other resource alone, so an audited read is not read again", async () => {
    const load = vi.fn(() => Promise.resolve("audit events"));
    const { result } = renderHook(() => useResource(load), { wrapper: LanguageProvider });
    await waitFor(() => {
      expect(result.current.data).toBe("audit events");
    });

    act(() => {
      textLanguageSaved();
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("never reads an audited read again for it, so the server records one read", async () => {
    const read = vi.fn(() => Promise.resolve("models/gold/fact_sales.sql"));
    const { result } = renderHook(() => useRecordedRead(read), { wrapper: LanguageProvider });
    await waitFor(() => {
      expect(result.current.data).toBe("models/gold/fact_sales.sql");
    });

    act(() => {
      textLanguageSaved();
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("reads a recorded read of catalog texts again when it follows the language", async () => {
    const read = vi.fn(() => Promise.resolve("revenue"));
    const { result } = renderHook(() => useRecordedRead(read, { followsTextLanguage: true }), {
      wrapper: LanguageProvider,
    });
    await waitFor(() => {
      expect(result.current.data).toBe("revenue");
    });

    act(() => {
      textLanguageSaved();
    });

    await waitFor(() => {
      expect(read).toHaveBeenCalledTimes(2);
    });
  });

  it("reads a list's first page again once a language is saved", async () => {
    const load = vi.fn(() => Promise.resolve({ items: ["revenue"], nextCursor: null }));
    const { result } = renderHook(
      () => useCursorPages("glossary", load, "", undefined, { followsTextLanguage: true }),
      { wrapper: LanguageProvider },
    );
    await waitFor(() => {
      expect(result.current.items).toEqual(["revenue"]);
    });

    act(() => {
      textLanguageSaved();
    });

    await waitFor(() => {
      expect(load).toHaveBeenCalledTimes(2);
    });
    expect(result.current.items).toEqual(["revenue"]);
  });

  it("leaves a list that shows no catalog texts alone", async () => {
    const load = vi.fn(() => Promise.resolve({ items: ["event"], nextCursor: null }));
    const { result } = renderHook(() => useCursorPages("audit", load), {
      wrapper: LanguageProvider,
    });
    await waitFor(() => {
      expect(result.current.items).toEqual(["event"]);
    });

    act(() => {
      textLanguageSaved();
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(load).toHaveBeenCalledTimes(1);
  });
});
