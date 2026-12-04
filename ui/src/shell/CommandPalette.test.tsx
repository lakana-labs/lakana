import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18next from "i18next";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import type { SearchKindsOut } from "../api/search";
import { ENVIRONMENTS, preloadJobsScreen } from "../test/jobs";
import { renderShell } from "../test/render";
import { aColumnHit, aPersonHit, aTableHit, aTermHit, kindsOf } from "../test/search";
import type { FakeAnswer, FakeRoute, FakeServer } from "../test/server";

let field: HTMLInputElement | null = null;

afterEach(() => {
  field?.remove();
  field = null;
});

/**
 * Renders the shell at Home and waits for it.
 *
 * @param options - Passed on to {@link renderShell}.
 * @returns The shell.
 */
async function shellAtHome(
  options: Parameters<typeof renderShell>[1] = {},
): Promise<ReturnType<typeof renderShell>> {
  const shell = renderShell("/", options);
  await screen.findByRole("heading", { level: 1, name: "Home" });
  return shell;
}

describe("CommandPalette", () => {
  beforeAll(preloadJobsScreen);

  it.each([
    ["Control", { ctrlKey: true }],
    ["Meta", { metaKey: true }],
  ] as const)("%s+K opens the palette, even from a text field", async (_name, modifier) => {
    await shellAtHome();
    field = document.createElement("input");
    field.setAttribute("aria-label", "A text field");
    document.body.append(field);
    field.focus();

    const notPrevented = fireEvent.keyDown(field, { key: "k", ...modifier });

    expect(notPrevented).toBe(false);
    expect(await screen.findByRole("dialog", { name: "Search" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveFocus();
  });

  it("ignores K without a modifier, with Shift or Alt, and other keys", async () => {
    await shellAtHome();

    expect(fireEvent.keyDown(document.body, { key: "k" })).toBe(true);
    expect(fireEvent.keyDown(document.body, { key: "j", ctrlKey: true })).toBe(true);
    expect(fireEvent.keyDown(document.body, { key: "K", ctrlKey: true, shiftKey: true })).toBe(
      true,
    );
    expect(fireEvent.keyDown(document.body, { key: "k", ctrlKey: true, altKey: true })).toBe(true);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens with a capital K too (Caps Lock)", async () => {
    await shellAtHome();

    fireEvent.keyDown(document.body, { key: "K", ctrlKey: true });

    expect(await screen.findByRole("dialog", { name: "Search" })).toBeInTheDocument();
  });

  it("lists one Go-to command per visible area, then Help's commands", async () => {
    const { user } = await shellAtHome({ access: new Set(["home", "catalog", "settings"]) });

    await user.keyboard("{Control>}k{/Control}");

    const menu = await screen.findByRole("menu");
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual([
      "Go to Home",
      "Go to Catalog",
      "Go to Settings",
      "Take the tour again",
      "Keyboard shortcuts",
    ]);
    expect(screen.getByRole("searchbox")).toHaveAttribute(
      "placeholder",
      "Go to a place or run a command",
    );
  });

  it("filters as you type and says when nothing matches", async () => {
    const { user } = await shellAtHome();
    await user.keyboard("{Control>}k{/Control}");
    await screen.findByRole("menu");

    await user.keyboard("conn");
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "Go to Connections",
    ]);

    await user.keyboard("zz");
    expect(screen.queryAllByRole("menuitem", { name: /^Go to/ })).toEqual([]);
    expect(
      within(screen.getByRole("menu", { name: "Places and commands" })).getByText(
        "Nothing matches “connzz”.",
      ),
    ).toBeInTheDocument();
  });

  it("announces how many commands match, or that none does", async () => {
    const { user } = await shellAtHome();
    await user.keyboard("{Control>}k{/Control}");
    const dialog = await screen.findByRole("dialog", { name: "Search" });
    const status = within(dialog).getByRole("status");
    expect(status).toHaveTextContent(/^$/);
    expect(status).toHaveClass("visually-hidden");

    await user.keyboard("go");
    expect(status).toHaveTextContent("6 results");
    await user.keyboard("{Backspace}{Backspace}conn");
    expect(status).toHaveTextContent("1 result");
    await user.keyboard("zz");
    expect(within(dialog).getByRole("status")).toBe(status);
    expect(status).toHaveTextContent("Nothing matches “connzz”.");
  });

  it("names the list of commands apart from the dialog and the field", async () => {
    const { user } = await shellAtHome();
    await user.keyboard("{Control>}k{/Control}");

    expect(await screen.findByRole("menu", { name: "Places and commands" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search" })).toBeInTheDocument();
  });

  it("makes the list a tab stop, since it scrolls once matches fill it", async () => {
    const { user } = await shellAtHome();
    await user.keyboard("{Control>}k{/Control}");

    expect(await screen.findByRole("menu", { name: "Places and commands" })).toHaveAttribute(
      "tabindex",
      "0",
    );
  });

  it("opens the Catalog at the last choice, like the menu's link", async () => {
    window.localStorage.setItem(
      "lakana.catalog.admin",
      JSON.stringify({ environment: "prod", namespace: "gold" }),
    );
    const { user, router } = renderShell("/catalog?env=staging");
    await screen.findByText(/There is no environment named staging/);

    await user.keyboard("{Control>}k{/Control}");
    await user.click(await screen.findByRole("menuitem", { name: "Go to Catalog" }));

    await waitFor(() => {
      expect(router.state.location.search).toBe("?env=prod&ns=gold");
    });
  });

  it("Enter goes to the area and closes; Escape closes and returns focus", async () => {
    const { user, router } = await shellAtHome();
    const search = screen.getByRole("button", { name: "Search" });

    await user.click(search);
    await screen.findByRole("dialog", { name: "Search" });
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(search).toHaveFocus();
    });

    await user.click(search);
    await screen.findByRole("dialog", { name: "Search" });
    await user.keyboard("jobs");
    await user.keyboard("{ArrowDown}{Enter}");

    // Jobs loads its screen on demand: the router commits the address once the chunk is in.
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/jobs");
    });
    expect(await screen.findByRole("heading", { level: 1, name: "Jobs" })).toHaveFocus();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("the Search button opens the same palette", async () => {
    const { user } = await shellAtHome();

    await user.click(screen.getByRole("button", { name: "Search" }));

    const dialog = await screen.findByRole("dialog", { name: "Search" });
    expect(within(dialog).getAllByRole("menuitem")).toHaveLength(8);
  });
});

const PROD = "GET /api/v1/environments/prod/search/kinds";
const LIST = "GET /api/v1/environments";
const ADDRESS = "/?env=prod";

const TABLES = [
  aTableHit({ name: "gold.station_ranking", table: "station_ranking" }),
  aTableHit({
    name: "gold.station_names",
    table: "station_names",
    matched: "label",
    snippet: "Station names",
  }),
  aTableHit({ name: "gold.stations", table: "stations" }),
];

const SOME: SearchKindsOut = kindsOf({
  table: { count: 7, results: TABLES },
  column: { count: 1, results: [aColumnHit()] },
});

/**
 * The routes of a palette test: the environments and the answer of the search in prod.
 *
 * @param answer - What the search answers.
 * @returns The routes.
 */
function routes(answer: FakeRoute = { status: 200, body: SOME }): Record<string, FakeRoute> {
  return { [LIST]: { status: 200, body: ENVIRONMENTS }, [PROD]: answer };
}

/**
 * Opens the palette and types.
 *
 * @param shell - The rendered shell.
 * @param shell.user - The user-event session.
 * @param text - What to type.
 */
async function typeInPalette(
  shell: { user: ReturnType<typeof userEvent.setup> },
  text: string,
): Promise<void> {
  await shell.user.keyboard("{Control>}k{/Control}");
  await screen.findByRole("menu");
  await shell.user.keyboard(text);
}

/**
 * The searches the fake server saw.
 *
 * @param server - The fake server.
 * @returns Their paths.
 */
function searches(server: FakeServer): string[] {
  return server.sent.filter((r) => r.path.includes("/search/kinds")).map((r) => r.path);
}

describe("CommandPalette's matches", () => {
  it("shows the top matches per kind above the commands", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "sta");

    await screen.findByRole("group", { name: "Tables" });
    expect(searches(shell.server)).toEqual([
      "/api/v1/environments/prod/search/kinds?q=sta&per_kind=3",
    ]);
    expect(screen.getAllByRole("group")).toHaveLength(2);
    expect(screen.getAllByRole("group")[0]).toHaveAccessibleName("Tables");
    expect(screen.getAllByRole("group")[1]).toHaveAccessibleName("Columns");
    const tables = within(screen.getByRole("group", { name: "Tables" })).getAllByRole("menuitem");
    expect(tables).toHaveLength(3);
    expect(tables[0]).toHaveTextContent("gold.station_ranking");
    expect(tables[0]).toHaveTextContent("prod");
    expect(tables[1]).toHaveTextContent("in its label: Station names");
    const columns = within(screen.getByRole("group", { name: "Columns" })).getAllByRole("menuitem");
    expect(columns).toHaveLength(1);
    expect(columns[0]).toHaveTextContent("station_id");
    expect(screen.queryByRole("group", { name: "Runs" })).not.toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: /See all 8 results for “sta”/ }),
    ).toBeInTheDocument();
  });

  it("opens a match with Enter", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await typeInPalette(shell, "sta");
    await screen.findByRole("group", { name: "Columns" });

    await shell.user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{Enter}");

    await waitFor(() => {
      expect(shell.router.state.location.pathname).toBe(
        "/catalog/prod/gold/station_ranking/columns",
      );
    });
    expect(shell.router.state.location.search).toContain("station_id");
    expect(screen.queryByRole("dialog", { name: "Search" })).not.toBeInTheDocument();
  });

  it("opens the results page from See all", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await typeInPalette(shell, "sta");

    await shell.user.click(await screen.findByRole("menuitem", { name: /See all/ }));

    await waitFor(() => {
      expect(shell.router.state.location.pathname).toBe("/search");
    });
    expect(shell.router.state.location.search).toBe("?q=sta&env=prod");
    expect(screen.queryByRole("dialog", { name: "Search" })).not.toBeInTheDocument();
  });

  it("writes 100+ in See all when a count is capped", async () => {
    const shell = renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: kindsOf({ table: { count: 100, capped: true, results: TABLES } }),
      }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "sta");

    expect(
      await screen.findByRole("menuitem", { name: "See all 100+ results for “sta” ›" }),
    ).toBeInTheDocument();
  });

  it("says one result in the singular", async () => {
    const shell = renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: kindsOf({ table: { count: 1, results: [aTableHit()] } }),
      }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "sta");

    expect(
      await screen.findByRole("menuitem", { name: "See all 1 result for “sta” ›" }),
    ).toBeInTheDocument();
  });

  it("still filters the commands while it shows matches", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await typeInPalette(shell, "jo");

    await screen.findByRole("group", { name: "Tables" });

    expect(screen.getByRole("menuitem", { name: "Go to Jobs" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Places and commands" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Go to Catalog" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("menuitem", { name: /gold\./ }).length).toBeGreaterThan(0);
  });

  it("shows only the commands under two characters", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "j");

    expect(screen.getByRole("menuitem", { name: "Go to Jobs" })).toBeInTheDocument();
    expect(screen.queryByRole("group")).not.toBeInTheDocument();
    expect(screen.queryByText(/Searching/)).not.toBeInTheDocument();
  });

  it("says the search failed and keeps the commands", async () => {
    const shell = renderShell(ADDRESS, {
      routes: routes({ status: 503, body: { detail: "Down." } }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "go");

    expect(
      await screen.findByText("Search cannot reach the server; type again to retry."),
    ).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Go to Home" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /See all/ })).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Search cannot reach the server; type again to retry.",
    );
  });

  it("shows the server's refusal of a text", async () => {
    const shell = renderShell(ADDRESS, {
      routes: routes({ status: 422, body: { detail: "The text has a hidden character." } }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await shell.user.keyboard("{Control>}k{/Control}");
    await screen.findByRole("menu");

    await shell.user.paste("go\u0000");

    expect(await screen.findByText("The text has a hidden character.")).toBeInTheDocument();
    expect(screen.queryByText(/cannot reach the server/)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("The text has a hidden character.");
  });

  it("says nothing matches in the environment or the commands", async () => {
    const shell = renderShell(ADDRESS, { routes: routes({ status: 200, body: kindsOf({}) }) });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await typeInPalette(shell, "zzq");

    await waitFor(() => {
      expect(searches(shell.server)).toHaveLength(1);
    });

    expect(
      await within(screen.getByRole("menu")).findByText(
        "Nothing in prod or among the commands matches “zzq”.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /See all/ })).not.toBeInTheDocument();
  });

  it("announces the number of matches", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    const { user } = shell;
    await user.keyboard("{Control>}k{/Control}");
    const dialog = await screen.findByRole("dialog", { name: "Search" });
    const status = within(dialog).getByRole("status");

    await user.keyboard("sta");

    await waitFor(() => {
      expect(status).toHaveTextContent("8 matches in prod");
    });
  });

  it("never shows a kind the server did not search", async () => {
    const shell = renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: kindsOf({
          table: { count: 1, results: [aTableHit()] },
          principal: { searched: false, count: 2, results: [aPersonHit()] },
          term: { count: 0, results: [aTermHit()] },
        }),
      }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "sta");

    await screen.findByRole("group", { name: "Tables" });
    expect(screen.queryByText("ada.berg")).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "People" })).not.toBeInTheDocument();
  });

  it("leaves out a hit without a page", async () => {
    const shell = renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: kindsOf({
          table: { count: 2, results: [aTableHit({ namespace: null }), aTableHit()] },
        }),
      }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "sta");

    const tables = await screen.findByRole("group", { name: "Tables" });
    expect(within(tables).getAllByRole("menuitem")).toHaveLength(1);
  });

  it("says Searching only once a second has passed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderShell(ADDRESS, { routes: routes(() => new Promise<FakeAnswer>(() => undefined)) });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await screen.findByRole("heading", { level: 1, name: "Home" });
      await user.keyboard("{Control>}k{/Control}");
      await screen.findByRole("menu");
      await user.keyboard("sta");

      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
      });
      expect(screen.queryByText("Searching prod…")).not.toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(600);
      });
      expect(screen.getByText("Searching prod…")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("announces a capped number of matches with a plus", async () => {
    const shell = renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: kindsOf({ table: { count: 100, capped: true, results: TABLES } }),
      }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await typeInPalette(shell, "sta");

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("100+ matches in prod.");
    });
  });

  it("searches nothing again when the interface language changes", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await typeInPalette(shell, "sta");
    await screen.findByRole("group", { name: "Tables" });

    await act(async () => {
      await i18next.changeLanguage("en-GB");
    });
    await screen.findByRole("group", { name: "Tables" });
    await new Promise((resolve) => setTimeout(resolve, 400));
    await act(async () => {
      await i18next.changeLanguage("en");
    });

    expect(searches(shell.server)).toHaveLength(1);
  });

  it("reads no environments while the address names one", async () => {
    const shell = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await typeInPalette(shell, "sta");
    await screen.findByRole("group", { name: "Tables" });

    expect(shell.server.sent.filter((r) => r.path === "/api/v1/environments")).toHaveLength(0);
  });

  it("reads the environments only after two characters when the address names none", async () => {
    const shell = renderShell("/", {
      routes: {
        ...routes(),
        "GET /api/v1/environments/dev/search/kinds": { status: 200, body: SOME },
      },
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    const listed = (): number =>
      shell.server.sent.filter((r) => r.path === "/api/v1/environments").length;
    await shell.user.keyboard("{Control>}k{/Control}");
    await screen.findByRole("menu");
    await shell.user.keyboard("s");
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(listed()).toBe(0);

    await shell.user.keyboard("t");

    await screen.findByRole("group", { name: "Tables" }, { timeout: 3000 });
    expect(listed()).toBe(1);
    expect(searches(shell.server)[0]).toContain("/environments/dev/search/kinds");
  });
});
