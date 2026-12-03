import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderShell } from "../test/render";
import { expectPending, held } from "../test/pending";
import { type FakeRoute, whoami } from "../test/server";

const LANGUAGES = {
  status: 200,
  body: { main_language: "en", languages: ["de", "en", "fr"] },
} as const;

/**
 * What `GET /api/v1/whoami` answers for the signed-in admin, with a stored language.
 *
 * @param language - The stored language, or null.
 * @returns The route.
 */
function stored(language: string | null): FakeRoute {
  return { status: 200, body: { ...(whoami("admin", true) as object), language } };
}

/**
 * Renders the shell, opens the user menu and chooses the language item.
 *
 * @param routes - The server's routes beyond the defaults.
 * @param strict - Whether to render under StrictMode.
 * @param beforeOpening - Called once the menu is open, just before the item is chosen.
 * @returns The shell and the dialog, once it shows its choices or what went wrong.
 */
async function open(
  routes: Record<string, FakeRoute> = {},
  strict = false,
  beforeOpening: () => void = () => undefined,
) {
  const shell = renderShell("/", {
    strict,
    routes: {
      "GET /api/v1/tables/languages": LANGUAGES,
      "GET /api/v1/whoami": stored(null),
      ...routes,
    },
  });
  await screen.findByRole("heading", { level: 1, name: "Home" });
  await shell.user.click(screen.getByRole("button", { name: "Signed in as admin" }));
  const item = await screen.findByRole("menuitem", { name: "Language of table and column texts…" });
  beforeOpening();
  await shell.user.click(item);
  const dialog = await screen.findByRole("dialog", { name: "Language of table and column texts" });
  return { ...shell, dialog };
}

/**
 * The PATCH requests the server received.
 *
 * @param server - The fake server.
 * @param server.sent - What it received.
 * @returns The bodies of the PATCHes.
 */
function patches(server: { sent: { method: string; body?: unknown }[] }): unknown[] {
  return server.sent.filter((request) => request.method === "PATCH").map((r) => r.body);
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("TextLanguageDialog", () => {
  it("offers Automatic and each language, the stored one chosen", async () => {
    const { dialog } = await open({ "GET /api/v1/whoami": stored("de") });

    const group = await within(dialog).findByRole("radiogroup", {
      name: "Language of table and column texts",
    });
    await waitFor(() => {
      expect(within(group).getAllByRole("radio")).toHaveLength(4);
    });
    const names = within(group)
      .getAllByRole("radio")
      .map((radio) => radio.closest("label")?.textContent);
    expect(names[0]).toMatch(/^Automatic/u);
    expect(names[1]).toMatch(/^German/u);
    expect(names[2]).toMatch(/^English/u);
    expect(names[3]).toMatch(/^French/u);
    expect(within(group).getByRole("radio", { name: /^German/u })).toBeChecked();
    expect(within(group).getByRole("radio", { name: /^Automatic/u })).not.toBeChecked();
    expect(within(dialog).getByText(/saved with your account/u)).toBeInTheDocument();
    expect(within(dialog).getByText(/here and in the lakana command line/u)).toBeInTheDocument();
  });

  it("chooses Automatic when nothing is stored", async () => {
    const { dialog } = await open();

    expect(await within(dialog).findByRole("radio", { name: /^Automatic/u })).toBeChecked();
  });

  it("says Automatic means the browser's language, then the main one", async () => {
    vi.spyOn(window.navigator, "language", "get").mockReturnValue("fr-CH");
    const { dialog } = await open();

    await within(dialog).findByRole("radio", { name: /^Automatic/u });
    expect(
      within(dialog).getByText("Your browser's language (Swiss French), else English"),
    ).toBeInTheDocument();
  });

  it("shows a tag the browser cannot name as it is, with no second tag after it", async () => {
    const { dialog } = await open({
      "GET /api/v1/tables/languages": {
        status: 200,
        body: { main_language: "en", languages: ["en", "x-lab"] },
      },
    });

    const radio = await within(dialog).findByRole("radio", { name: "x-lab" });
    expect(radio.closest("label")?.querySelector(".text-language-tag")).toBeNull();
    expect(within(dialog).getByRole("radio", { name: "English en" })).toBeInTheDocument();
  });

  it("saves a language with one request and says where it shows", async () => {
    const answer = held();
    const { user, dialog, server } = await open({
      "PATCH /api/v1/whoami": () => answer.route().then((a) => ({ ...a })),
    });

    await user.click(await within(dialog).findByRole("radio", { name: /^French/u }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expectPending(within(dialog).getByRole("button", { name: /Save/u }));
    answer.release({ status: 200, body: { ...(whoami("admin", true) as object), language: "fr" } });

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(patches(server)).toEqual([{ language: "fr" }]);
    expect(
      screen.getByText("Table and column texts now show in French on the pages you open."),
    ).toBeInTheDocument();
    expect(
      screen
        .getByText("Table and column texts now show in French on the pages you open.")
        .closest("[aria-live=polite]"),
    ).not.toBeNull();
  });

  it("saves Automatic as no preference", async () => {
    const { user, dialog, server } = await open({
      "GET /api/v1/whoami": stored("de"),
      "PATCH /api/v1/whoami": { status: 200, body: whoami("admin", true) },
    });

    await user.click(await within(dialog).findByRole("radio", { name: /^Automatic/u }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(patches(server)).toEqual([{ language: null }]);
    expect(
      screen.getByText(
        "Table and column texts now follow your browser's language on the pages you open.",
      ),
    ).toBeInTheDocument();
  });

  it("closes without a request when nothing changed", async () => {
    const { user, dialog, server } = await open({ "GET /api/v1/whoami": stored("de") });

    await within(dialog).findByRole("radio", { name: /^German/u });
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(patches(server)).toEqual([]);
    expect(screen.queryByText(/now show in/u)).not.toBeInTheDocument();
  });

  it("shows a stored language the catalog has no text in, and says so", async () => {
    const { user, dialog } = await open({ "GET /api/v1/whoami": stored("ja") });

    const japanese = await within(dialog).findByRole("radio", { name: /^Japanese/u });
    expect(japanese).toBeChecked();
    expect(within(dialog).getByText("No table or term has texts in it yet.")).toBeInTheDocument();
    // Automatic stays one press away.
    await user.click(within(dialog).getByRole("radio", { name: /^Automatic/u }));
    expect(within(dialog).getByRole("radio", { name: /^Automatic/u })).toBeChecked();
  });

  it("shows the server's refusal and stays open", async () => {
    const { user, dialog, server } = await open({
      "PATCH /api/v1/whoami": {
        status: 422,
        body: { detail: "That is not a language tag.", type: "ValidationError" },
      },
    });

    await user.click(await within(dialog).findByRole("radio", { name: /^French/u }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "That is not a language tag.",
    );
    await waitFor(() => {
      expect(patches(server)).toHaveLength(1);
    });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("keeps the choice and offers Save again when the server cannot be reached", async () => {
    const { user, dialog, server } = await open({
      "PATCH /api/v1/whoami": {
        status: 503,
        body: { detail: "The server is busy; try again.", type: "ServiceUnavailable" },
      },
    });

    await user.click(await within(dialog).findByRole("radio", { name: /^French/u }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "The server is busy; try again.",
    );
    expect(within(dialog).getByRole("radio", { name: /^French/u })).toBeChecked();
    server.route({
      "PATCH /api/v1/whoami": {
        status: 200,
        body: { ...(whoami("admin", true) as object), language: "fr" },
      },
    });
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(patches(server)).toEqual([{ language: "fr" }, { language: "fr" }]);
  });

  it("shows the error state with Try again when the choices cannot be read", async () => {
    const { user, dialog, server } = await open({
      "GET /api/v1/tables/languages": {
        status: 503,
        body: { detail: "The server is busy; try again.", type: "ServiceUnavailable" },
      },
    });

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "The server is busy; try again.",
    );
    expect(within(dialog).queryByRole("radiogroup")).not.toBeInTheDocument();
    server.route({ "GET /api/v1/tables/languages": LANGUAGES });
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));

    expect(await within(dialog).findByRole("radio", { name: /^French/u })).toBeInTheDocument();
  });

  it("reads once per open in StrictMode", async () => {
    let counting = false;
    let whoamiReads = 0;
    const me = stored("de");
    const { server } = await open(
      {
        "GET /api/v1/whoami": () => {
          whoamiReads += counting ? 1 : 0;
          return me as { status: number };
        },
      },
      true,
      () => {
        counting = true;
      },
    );

    await screen.findByRole("radio", { name: /^German/u });
    const languages = server.sent.filter((r) => r.path === "/api/v1/tables/languages");
    expect(languages).toHaveLength(1);
    expect(whoamiReads).toBe(1);
  });

  it("returns the focus to the menu button on Close", async () => {
    const { user, dialog } = await open();

    await within(dialog).findByRole("radio", { name: /^French/u });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Signed in as admin" })).toHaveFocus();
    });
  });

  it("returns the focus to the menu button on Escape", async () => {
    const { user, dialog } = await open();

    await within(dialog).findByRole("radio", { name: /^French/u });
    await user.keyboard("{Escape}");

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Signed in as admin" })).toHaveFocus();
    });
  });

  it("sends no lang on any read", async () => {
    const { user, dialog, server } = await open({
      "PATCH /api/v1/whoami": { status: 200, body: whoami("admin", true) },
    });

    await user.click(await within(dialog).findByRole("radio", { name: /^French/u }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(patches(server)).toHaveLength(1);
    });

    for (const request of server.sent) {
      expect(new URL(request.path, "http://x").searchParams.has("lang")).toBe(false);
    }
  });
});
