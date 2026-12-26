import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18next from "i18next";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SearchKindsOut } from "../api/search";
import { readRemembered, writeRemembered } from "../shell/remembered";
import { ENVIRONMENTS } from "../test/jobs";
import { textLanguageSaved } from "../shell/textLanguage";
import { held } from "../test/pending";
import { renderShell } from "../test/render";
import { aColumnHit, aPersonHit, aRunHit, aTableHit, aTermHit, kindsOf } from "../test/search";
import type { FakeAnswer, FakeRoute, FakeServer } from "../test/server";

/** A request the fake server saw. */
type SentRequest = FakeServer["sent"][number];

const KINDS = "GET /api/v1/environments/prod/search/kinds";
const DEV_KINDS = "GET /api/v1/environments/dev/search/kinds";
const LIST = "GET /api/v1/environments";
const ADDRESS = "/search?q=station&env=prod";

const SOME: SearchKindsOut = kindsOf({
  table: { count: 12, results: [aTableHit()] },
  column: { count: 1, results: [aColumnHit()] },
  run: { count: 1, results: [aRunHit()] },
  principal: { count: 0 },
  term: { count: 1, results: [aTermHit()] },
});

/**
 * The environments every test lists, and the answer of a search.
 *
 * @param answer - What the kinds route answers.
 * @param more - Other routes.
 * @returns The routes.
 */
function routes(
  answer: FakeRoute = { status: 200, body: SOME },
  more: Record<string, FakeRoute> = {},
): Record<string, FakeRoute> {
  return { [LIST]: { status: 200, body: ENVIRONMENTS }, [KINDS]: answer, ...more };
}

/**
 * The searches the server saw.
 *
 * @param server - The fake server.
 * @param route - The route's path.
 * @returns The requests.
 */
function reads(
  server: FakeServer,
  route = "/api/v1/environments/prod/search/kinds",
): SentRequest[] {
  return server.sent.filter((request) => request.path.startsWith(route));
}

/**
 * The reads of the environments list.
 *
 * @param server - The fake server.
 * @returns The requests.
 */
function listReads(server: FakeServer): SentRequest[] {
  return server.sent.filter((request) => request.path === "/api/v1/environments");
}

/**
 * The text of a kind's section heading.
 *
 * @returns The headings of the page's sections, in order.
 */
function headings(): string[] {
  return screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
}

/** The one line a screen reader hears. */
const SAID = "p[role='status']";
/** The text a person sees, not the line read out. */
const SEEN = "p:not([role='status'])";

afterEach(() => {
  vi.useRealTimers();
});

describe("SearchScreen", () => {
  it("searches the address's text in its environment, five per kind", async () => {
    const { server } = renderShell(ADDRESS, { routes: routes() });

    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    const [request] = reads(server);
    expect(request?.path).toBe("/api/v1/environments/prod/search/kinds?q=station&per_kind=5");
    expect(request?.path).not.toContain("lang");
    expect(screen.getByRole("heading", { level: 1, name: "Search" })).toBeInTheDocument();
    expect(
      screen.getByRole("searchbox", { name: "Search tables, columns, runs, people and terms" }),
    ).toHaveValue("station");
    expect(screen.getByRole("searchbox")).toHaveAttribute("maxlength", "200");
    expect(readRemembered("lakana.search.environment")).toBe("prod");
  });

  it("keeps the results on screen while they are read in a newly saved language", async () => {
    const { server } = renderShell(ADDRESS, { routes: routes() });
    const tables = await screen.findByRole("heading", { level: 2, name: "Tables · 12" });
    const live = document.querySelector(".search-results")?.previousElementSibling;
    const said = live?.textContent;
    expect(said).toMatch(/^Found /);
    const slow = held();
    server.route({ [KINDS]: () => slow.route() });

    act(() => {
      textLanguageSaved();
    });
    await waitFor(() => {
      expect(reads(server)).toHaveLength(2);
    });

    expect(tables).toBeInTheDocument();
    expect(screen.queryByText("Searching prod…")).toBeNull();
    expect(live?.textContent).toBe(said);
    await act(async () => {
      slow.release({ status: 200, body: SOME });
      await Promise.resolve();
    });
    expect(screen.getByRole("heading", { level: 2, name: "Tables · 12" })).toBe(tables);
    expect(live?.textContent).toBe(said);
  });

  it("shows the sections in the order Tables, Columns, Runs, People, Terms", async () => {
    const shuffled: SearchKindsOut = {
      items: [
        ...kindsOf({
          table: { count: 1, results: [aTableHit()] },
          column: { count: 1, results: [aColumnHit()] },
          run: { count: 1, results: [aRunHit()] },
          principal: { count: 1, results: [aPersonHit()] },
          term: { count: 1, results: [aTermHit()] },
        }).items,
      ].reverse(),
    };
    renderShell(ADDRESS, { routes: routes({ status: 200, body: shuffled }) });

    await screen.findByRole("heading", { level: 2, name: "Tables · 1" });

    expect(headings()).toEqual([
      "Tables · 1",
      "Columns · 1",
      "Runs · 1",
      "People · 1",
      "Terms · 1",
    ]);
  });

  it("lists the searched kinds without a hit on one quiet line at the end", async () => {
    renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: kindsOf({ table: { count: 1, results: [aTableHit()] } }),
      }),
    });

    const line = await screen.findByText(/^No matches in /);

    expect(line).toHaveTextContent("No matches in Columns · 0, Runs · 0, People · 0, Terms · 0.");
    expect(line).toHaveClass("second");
    expect(headings()).toEqual(["Tables · 1"]);
  });

  it("shows a kind a newer server adds last, by its name as sent, its hits as plain text", async () => {
    const hit = { ...aTableHit(), kind: "contract", name: "orders_v2" };
    const body = {
      items: [{ ...SOME.items[0], kind: "contract", count: 1, results: [hit] }, ...SOME.items],
    };
    renderShell(ADDRESS, { routes: routes({ status: 200, body }) });

    const section = await screen.findByRole("region", { name: "contract · 1" });
    expect(headings().at(-1)).toBe("contract · 1");
    expect(within(section).getByText("orders_v2")).toBeInTheDocument();
    expect(within(section).queryByRole("link")).toBeNull();
    expect(screen.queryByText(/search\.kind/)).toBeNull();
  });

  it("never shows a kind the server did not search", async () => {
    const answer = kindsOf({ table: { count: 1, results: [aTableHit()] } });
    renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: {
          items: answer.items.map((group) =>
            group.kind === "principal" ? { ...group, searched: false } : group,
          ),
        },
      }),
    });

    const line = await screen.findByText(/^No matches in /);

    expect(line).not.toHaveTextContent("People");
    expect(screen.queryByText(/People/)).toBeNull();
  });

  it("says in one sentence what was searched and where when nothing matches", async () => {
    const answer = kindsOf({});
    renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: {
          items: answer.items.map((group) =>
            group.kind === "principal" ? { ...group, searched: false } : group,
          ),
        },
      }),
    });

    expect(
      await screen.findByText("No table, column, run, or term in prod matches “station”.", {
        selector: SEEN,
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/No matches in/)).toBeNull();
    expect(screen.queryByRole("heading", { level: 2 })).toBeNull();
  });

  it("says so when the server searched no kind at all", async () => {
    renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: { items: kindsOf({}).items.map((group) => ({ ...group, searched: false })) },
      }),
    });

    expect(
      await screen.findByText("You may not search anything in prod.", { selector: SEEN }),
    ).toBeInTheDocument();
  });

  it("replaces the text in the address after the pause, and at once on Enter", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const { server, router } = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });
    const field = screen.getByRole("searchbox");

    await user.clear(field);
    await user.type(field, "ranking");

    expect(router.state.location.search).toBe("?q=station&env=prod");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250);
    });
    await waitFor(() => {
      expect(reads(server)).toHaveLength(2);
    });
    expect(router.state.location.search).toBe("?q=ranking&env=prod");
    expect(router.state.historyAction).toBe("REPLACE");
    expect(reads(server)[1]?.path).toContain("q=ranking");

    await user.type(field, "s{Enter}");
    await user.type(field, "{Enter}");

    await waitFor(() => {
      expect(reads(server)).toHaveLength(3);
    });
    expect(router.state.location.search).toBe("?q=rankings&env=prod");
    // The pause that was running when Enter was pressed hands nothing on a second time.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(reads(server)).toHaveLength(3);
  });

  it("follows the address when it changes, as on Back", async () => {
    const { router } = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    await act(async () => {
      await router.navigate("/search?q=other&env=prod");
    });

    await waitFor(() => {
      expect(screen.getByRole("searchbox")).toHaveValue("other");
    });
  });

  it("shows only the newest text's answer", async () => {
    let release: (answer: FakeAnswer) => void = () => undefined;
    const slow = new Promise<FakeAnswer>((resolve) => {
      release = resolve;
    });
    const { router, server } = renderShell(ADDRESS, {
      routes: routes((request) =>
        request.path.includes("q=station")
          ? slow
          : {
              status: 200,
              body: kindsOf({ table: { count: 1, results: [aTableHit({ name: "gold.newest" })] } }),
            },
      ),
    });
    await waitFor(() => {
      expect(reads(server)).toHaveLength(1);
    });

    await act(async () => {
      await router.navigate("/search?q=newest&env=prod", { replace: true });
    });
    await screen.findByRole("heading", { level: 2, name: "Tables · 1" });
    expect(reads(server)[0]?.signal?.aborted).toBe(true);
    await act(async () => {
      release({ status: 200, body: kindsOf({ run: { count: 9, results: [aRunHit()] } }) });
      await slow;
    });

    expect(headings()).toEqual(["Tables · 1"]);
  });

  it("says it searches while it waits", async () => {
    let release: (answer: FakeAnswer) => void = () => undefined;
    const slow = new Promise<FakeAnswer>((resolve) => {
      release = resolve;
    });
    renderShell(ADDRESS, { routes: routes(() => slow) });

    expect(await screen.findByRole("status")).toHaveTextContent("Searching prod…");

    await act(async () => {
      release({ status: 200, body: SOME });
      await slow;
    });
    expect(await screen.findByRole("heading", { level: 2, name: "Tables · 12" })).toBeVisible();
    expect(screen.queryByText("Searching prod…")).toBeNull();
  });

  it("reads out each state of the search in one always-present status line", async () => {
    let release: (answer: FakeAnswer) => void = () => undefined;
    const slow = new Promise<FakeAnswer>((resolve) => {
      release = resolve;
    });
    renderShell(ADDRESS, { routes: routes(() => slow) });
    const status = (): HTMLElement | null => document.querySelector(SAID);

    await waitFor(() => {
      expect(status()).toHaveTextContent("Searching prod…");
    });
    const line = status();
    expect(line).toHaveClass("visually-hidden");
    expect(document.querySelectorAll("[role='status']")).toHaveLength(1);

    await act(async () => {
      release({ status: 200, body: SOME });
      await slow;
    });

    await waitFor(() => {
      expect(status()).toHaveTextContent("Found Tables · 12, Columns · 1, Runs · 1, Terms · 1.");
    });
    expect(status()).toBe(line);
    expect(document.querySelectorAll("[role='status']")).toHaveLength(1);
    cleanup();
    renderShell(ADDRESS, {
      routes: routes({
        status: 200,
        body: {
          items: kindsOf({ table: { count: 100, results: [aTableHit()] } }).items.map((group) => ({
            ...group,
            capped: group.kind === "table",
          })),
        },
      }),
    });
    await waitFor(() => {
      expect(document.querySelector(SAID)).toHaveTextContent("Found Tables · 100+.");
    });
  });

  it("reads out the no-match sentence, the refusal and the gone sentence", async () => {
    renderShell(ADDRESS, { routes: routes({ status: 200, body: kindsOf({}) }) });
    await waitFor(() => {
      expect(document.querySelector(SAID)).toHaveTextContent(
        "No table, column, run, person, or term in prod matches “station”.",
      );
    });
    cleanup();

    renderShell(ADDRESS, {
      routes: routes({ status: 422, body: { detail: "The search text is not allowed." } }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("The search text is not allowed.");
    // The alert says it; the status line stays empty so it is not read out twice.
    expect(document.querySelector(SAID)).toBeEmptyDOMElement();
    cleanup();

    renderShell(ADDRESS, {
      routes: routes({ status: 503, body: { detail: "Busy, try again." } }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Busy, try again.");
    expect(document.querySelector(SAID)).toBeEmptyDOMElement();
    cleanup();

    renderShell(ADDRESS, { routes: routes({ status: 404, body: { detail: "No environment." } }) });
    await waitFor(() => {
      expect(document.querySelector(SAID)).toHaveTextContent("prod does not exist any more.");
    });
  });

  it("asks for two characters before searching", async () => {
    const { server } = renderShell("/search?q=s&env=prod", { routes: routes() });

    expect(
      await screen.findByText("Type two or more characters to search prod."),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(listReads(server).length > 0).toBe(true);
    });
    expect(reads(server)).toHaveLength(0);
  });

  it("asks for two characters when there is no text", async () => {
    renderShell("/search?env=prod", { routes: routes() });

    expect(
      await screen.findByText("Type two or more characters to search prod."),
    ).toBeInTheDocument();
  });

  it("searches the environment chosen in the picker and remembers it", async () => {
    const { user, router, server } = renderShell(ADDRESS, {
      routes: routes(
        { status: 200, body: SOME },
        {
          [DEV_KINDS]: {
            status: 200,
            body: kindsOf({ table: { count: 3, results: [aTableHit()] } }),
          },
        },
      ),
    });
    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    await user.click(screen.getByRole("button", { name: /Environment/ }));
    await user.click(await screen.findByRole("option", { name: "dev" }));

    await screen.findByRole("heading", { level: 2, name: "Tables · 3" });
    expect(router.state.location.search).toBe("?q=station&env=dev");
    expect(readRemembered("lakana.search.environment")).toBe("dev");
    expect(reads(server, "/api/v1/environments/dev/search/kinds")).toHaveLength(1);
  });

  it("takes the remembered environment without one in the address", async () => {
    writeRemembered("lakana.search.environment", "prod");
    const { server } = renderShell("/search?q=station", {
      routes: routes({ status: 200, body: SOME }, { [DEV_KINDS]: { status: 200, body: SOME } }),
    });

    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    expect(reads(server)).toHaveLength(1);
    expect(reads(server, "/api/v1/environments/dev/search/kinds")).toHaveLength(0);
  });

  it("takes the first listed environment when none was remembered", async () => {
    const { server } = renderShell("/search?q=station", {
      routes: routes({ status: 200, body: SOME }, { [DEV_KINDS]: { status: 200, body: SOME } }),
    });

    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    expect(reads(server, "/api/v1/environments/dev/search/kinds")).toHaveLength(1);
  });

  it("says so when there is no environment to search", async () => {
    const { server } = renderShell("/search?q=station", {
      routes: { [LIST]: { status: 200, body: [] } },
    });

    const message = await screen.findByText("There is no environment you may search.");

    expect(message).toHaveClass("empty");
    expect(screen.queryByRole("button", { name: /Environment/ })).toBeNull();
    expect(server.sent.some((request) => request.path.includes("/search"))).toBe(false);
  });

  it("shows the error state when the environments cannot be read, and reads them again", async () => {
    const { user, server } = renderShell("/search?q=station", {
      routes: { [LIST]: { status: 503, body: { detail: "Busy, try again." } } },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("Busy, try again.");
    server.route({
      [LIST]: { status: 200, body: ENVIRONMENTS },
      [DEV_KINDS]: { status: 200, body: SOME },
    });
    await user.click(screen.getByRole("button", { name: "Try again" }));

    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });
  });

  it("shows the server's refusal of a text, not the error state", async () => {
    const { server } = renderShell(ADDRESS, {
      routes: routes({
        status: 422,
        body: { detail: "The search text may not contain control characters." },
      }),
    });

    const refusal = await screen.findByRole("alert");

    await waitFor(() => {
      expect(reads(server)).toHaveLength(1);
    });
    expect(refusal).toHaveClass("step-error");
    expect(refusal).toHaveTextContent("The search text may not contain control characters.");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByRole("searchbox")).toBeInTheDocument();
  });

  it("tells a refusal to read the environment in the server's words, with no Try again", async () => {
    const { server } = renderShell(ADDRESS, {
      routes: routes({
        status: 403,
        body: { detail: "You may not read the environment prod." },
      }),
    });

    const refusal = await screen.findByRole("alert");

    expect(reads(server)).toHaveLength(1);
    expect(refusal).toHaveClass("step-error");
    expect(refusal).toHaveTextContent("You may not read the environment prod.");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByRole("button", { name: /Environment/ })).toBeInTheDocument();
  });

  it("says it reads the environments while the list is on its way", async () => {
    let release: (answer: FakeAnswer) => void = () => undefined;
    const slow = new Promise<FakeAnswer>((resolve) => {
      release = resolve;
    });
    renderShell("/search?q=station", {
      routes: routes(undefined, { [LIST]: () => slow, [DEV_KINDS]: { status: 200, body: SOME } }),
    });

    expect(await screen.findByRole("status")).toHaveTextContent(
      "Reading the environments you may search…",
    );

    await act(async () => {
      release({ status: 200, body: ENVIRONMENTS });
      await slow;
    });
    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });
  });

  it("searches the asked environment although the list cannot be read", async () => {
    renderShell(ADDRESS, {
      routes: routes(undefined, { [LIST]: { status: 503, body: { detail: "Busy." } } }),
    });

    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says the environment is gone", async () => {
    const { server } = renderShell("/search?q=station&env=prod", {
      routes: routes({ status: 404, body: { detail: "No environment." } }),
    });

    expect(
      await screen.findByText("prod does not exist any more.", { selector: SEEN }),
    ).toBeInTheDocument();

    expect(reads(server)).toHaveLength(1);
    expect(screen.getByRole("button", { name: /Environment/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("shows the error state with Try again", async () => {
    let calls = 0;
    const { user, server } = renderShell(ADDRESS, {
      routes: routes(() => {
        calls += 1;
        return calls === 1
          ? { status: 503, body: { detail: "Busy, try again." } }
          : { status: 200, body: SOME };
      }),
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("Busy, try again.");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });
    expect(reads(server)).toHaveLength(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("reads once under StrictMode", async () => {
    const { server } = renderShell(ADDRESS, { routes: routes(), strict: true });

    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    expect(reads(server)).toHaveLength(1);
    expect(listReads(server)).toHaveLength(1);
  });

  it("does not read again when the interface language changes", async () => {
    const { server } = renderShell(ADDRESS, { routes: routes() });
    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });
    const count = (): number => reads(server).length + listReads(server).length;
    const before = count();

    try {
      await act(async () => {
        await i18next.changeLanguage("en-GB");
      });
    } finally {
      await act(async () => {
        await i18next.changeLanguage("en");
      });
    }

    expect(screen.getByRole("heading", { level: 2, name: "Tables · 12" })).toBeInTheDocument();
    expect(count()).toBe(before);
  });

  it("takes at most 200 characters", async () => {
    renderShell(`/search?q=${"a".repeat(200)}&env=prod`, { routes: routes() });
    await screen.findByRole("heading", { level: 2, name: "Tables · 12" });

    expect(screen.getByRole("searchbox")).toHaveAttribute("maxlength", "200");
    expect(screen.getByRole("searchbox")).toHaveValue("a".repeat(200));
  });
});
