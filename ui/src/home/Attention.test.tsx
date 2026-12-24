import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { preloadJobsScreen } from "../test/jobs";
import { renderShell } from "../test/render";
import { ADMIN_SESSION } from "../test/server";

const AT = "2026-11-10T08:00:00Z";

/**
 * A row of the server's answer that happened once.
 *
 * @param kind - What it reports.
 * @param environment - Its environment, or null.
 * @param title - Its name.
 * @param ref - What it opens.
 * @returns The row.
 */
function once(kind: string, environment: string | null, title: string, ref: string) {
  return { kind, environment, title, ref, at: AT, count: 1, since: null };
}

const ITEMS = [
  once("run_failed", "prod", "daily_sales", "run-1"),
  once("deploy_failed", "prod", "analytics", "deploy-1"),
  once("table_late", "prod", "gold.station_ranking", "gold.station_ranking"),
  once("check_failed", "dev", "not_null_station_id", "run-2"),
  once("query_failed", "dev", "Query 3f9c2a1b", "3f9c2a1b-q"),
  once("recovery_link_open", null, "sam", "link-1"),
  once("worker_lost", null, "worker-2.internal", "w-2"),
];

/**
 * Answers the attention route with these rows.
 *
 * @param items - The rows.
 * @param truncated - Whether the server cut more.
 * @returns The route.
 */
function answering(items: readonly object[], truncated = false) {
  return {
    "GET /api/v1/home/attention": {
      status: 200,
      body: { items, next_cursor: truncated ? "n1" : null },
    },
  };
}

/**
 * The attention region.
 *
 * @returns The region.
 */
async function region(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "Needs your attention" });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("Attention", () => {
  beforeAll(preloadJobsScreen);

  it("says Nothing needs your attention when the list is empty", async () => {
    renderShell("/");

    expect(await within(await region()).findByText("Nothing needs your attention.")).toBeVisible();
  });

  it("shows a kind it does not know by its code, with the neutral glyph, opening nothing", async () => {
    renderShell("/", {
      routes: answering([once("model_drifted", "prod", "gold.churn_model", "gold.churn_model")]),
    });

    const row = (await within(await region()).findByText("gold.churn_model")).closest("tr");
    expect(row).not.toBeNull();
    const pill = (row as HTMLElement).querySelector(".status-label");
    expect(pill).toHaveTextContent("model_drifted");
    expect(pill?.querySelector(".status-glyph-other")).not.toBeNull();
    expect(within(row as HTMLElement).queryByRole("link")).toBeNull();
  });

  it("shows a name to rename with its command, opening nothing", async () => {
    renderShell("/", {
      routes: answering([
        {
          ...once("legacy_name", "dev", "le.gacy", "le.gacy"),
          command: "lakana ns rename --parts le.gacy --to le_gacy --env dev",
        },
      ]),
    });

    const row = (await within(await region()).findByText("le.gacy")).closest("tr");
    expect(row).not.toBeNull();
    const cells = within(row as HTMLElement);
    expect(cells.getByText("Rename needed")).toBeVisible();
    expect(
      cells.getByText("lakana ns rename --parts le.gacy --to le_gacy --env dev"),
    ).toBeVisible();
    expect(cells.queryByRole("link")).toBeNull();
  });

  it.each([
    [0, "daily_sales", "Run failed", "prod", "/jobs/prod/runs/run-1"],
    [
      1,
      "analytics",
      "Deploy failed",
      "prod",
      "/jobs/deploys?environment=prod&repository=analytics",
    ],
    [2, "gold.station_ranking", "Late", "prod", "/catalog/prod/gold/station_ranking"],
    [3, "not_null_station_id", "Check failed", "dev", "/jobs/dev/runs/run-2"],
    [4, "Query 3f9c2a1b", "Query failed", "dev", "/queries/dev/runs/3f9c2a1b-q"],
    [5, "sam", "Recovery link open", "Instance", "/settings/sign-in/recovery-links"],
    [6, "worker-2.internal", "Worker down", "Instance", "/settings/status"],
  ])(
    "labels every row with its environment and state and opens its place (row %i, %s)",
    async (first, title, kind, env, path) => {
      const { user, router } = renderShell("/", { routes: answering(ITEMS.slice(first)) });

      const list = await region();
      const link = await within(list).findByRole("link", { name: title });
      const row = link.closest("tr") as HTMLElement;
      expect(within(row).getByText(kind).closest(".pill")).not.toBeNull();
      expect(within(row).getByText(env)).toHaveClass("env-label");

      await user.click(link);
      await waitFor(() => {
        expect(router.state.location.pathname + router.state.location.search).toBe(path);
      });
      cleanup();
    },
  );

  it.each([
    [1, "Line 3 · aws-access-token · commit c0ffee1 · rotate it"],
    [4, "Line 3 · aws-access-token · commit c0ffee1 and 4 versions in all · rotate it"],
  ])(
    "names a stored credential's line, rule and commit and opens its deploys (%i versions)",
    async (versions, second) => {
      const credential = {
        ...once("credential_stored", "prod", "assets/gold/fact_sales.sql", "version-1"),
        credential: {
          id: "c1",
          actions: [],
          repository: "analytics",
          path: "assets/gold/fact_sales.sql",
          line: 3,
          rule: "aws-access-token",
          commit: "c0ffee1234567890c0ffee1234567890c0ffee12",
          versions,
        },
      };
      const { user, router } = renderShell("/", { routes: answering([credential]) });

      const list = await region();
      const link = await within(list).findByRole("link", { name: "assets/gold/fact_sales.sql" });
      const row = link.closest("tr") as HTMLElement;
      expect(within(row).getByText("Credential stored").closest(".pill")).not.toBeNull();
      expect(within(row).getByText(second)).toBeVisible();
      await user.click(link);
      await waitFor(() => {
        expect(router.state.location.pathname + router.state.location.search).toBe(
          "/jobs/deploys?environment=prod&repository=analytics",
        );
      });
      cleanup();
    },
  );

  it("marks a stored credential rotated from its row and reads the list again", async () => {
    const row = {
      ...once("credential_stored", "prod", "assets/gold/fact_sales.sql", "version-1"),
      credential: {
        id: "c1",
        actions: ["rotate"],
        repository: "analytics",
        path: "assets/gold/fact_sales.sql",
        line: 3,
        rule: "aws-access-token",
        commit: "c0ffee1234567890c0ffee1234567890c0ffee12",
        versions: 1,
      },
    };
    const rotated = "POST /api/v1/environments/prod/stored-credentials/c1/rotated";
    let reads = 0;
    const { user } = renderShell("/", {
      routes: {
        "GET /api/v1/home/attention": () => {
          reads += 1;
          return { status: 200, body: { items: reads === 1 ? [row] : [], next_cursor: null } };
        },
        [rotated]: { status: 200, body: { marked: 1 } },
      },
    });

    const list = await region();
    await user.click(
      await within(list).findByRole("button", {
        name: "I rotated the credential in assets/gold/fact_sales.sql",
      }),
    );

    expect(await within(await region()).findByText("Nothing needs your attention.")).toBeVisible();
  });

  it("asks a person linked to the identity provider to confirm there first, and sends nothing", async () => {
    const credential = {
      id: "c1",
      actions: ["rotate"],
      repository: "analytics",
      path: "assets/gold/f.sql",
      line: 3,
      rule: "aws-access-token",
      commit: "c".repeat(40),
      versions: 1,
    };
    const assign = vi.fn();
    vi.stubGlobal("location", { assign, pathname: "/", search: "" });
    const rotated = "POST /api/v1/environments/prod/stored-credentials/c1/rotated";
    const { user, server } = renderShell("/", {
      routes: {
        ...answering([
          { ...once("credential_stored", "prod", "assets/gold/f.sql", "v1"), credential },
        ]),
        "GET /api/v1/sign-in/session": {
          status: 200,
          body: { ...ADMIN_SESSION, step_up_until: null, provider_linked: true },
        },
        "POST /api/v1/sign-in/oidc/step-up/start": {
          status: 200,
          body: { authorization_url: "https://id.example.org/authorize" },
        },
        [rotated]: { status: 200, body: { marked: 1 } },
      },
    });

    const list = await region();
    await user.click(await within(list).findByRole("button", { name: /assets\/gold\/f\.sql/ }));

    await waitFor(() => {
      expect(assign).toHaveBeenCalledWith("https://id.example.org/authorize");
    });
    expect(server.sent.map((request) => `${request.method} ${request.path}`)).not.toContain(
      rotated,
    );
    vi.unstubAllGlobals();
  });

  it("says why the server refused to mark it, and offers no button without the right", async () => {
    const credential = {
      id: "c1",
      actions: ["rotate"],
      repository: "analytics",
      path: "assets/gold/f.sql",
      line: 3,
      rule: "aws-access-token",
      commit: "c".repeat(40),
      versions: 1,
    };
    const rows = [
      { ...once("credential_stored", "prod", "assets/gold/f.sql", "v1"), credential },
      {
        ...once("credential_stored", "dev", "assets/gold/g.sql", "v2"),
        credential: { ...credential, id: "c2", path: "assets/gold/g.sql", actions: [] },
      },
    ];
    const { user } = renderShell("/", {
      routes: {
        ...answering(rows),
        "POST /api/v1/environments/prod/stored-credentials/c1/rotated": {
          status: 403,
          body: { detail: "You may not manage prod." },
        },
      },
    });

    const list = await region();
    await user.click(await within(list).findByRole("button", { name: /assets\/gold\/f\.sql/ }));

    expect(await within(list).findByRole("alert")).toHaveTextContent("You may not manage prod.");
    expect(within(list).getAllByRole("button", { name: /I rotated/ })).toHaveLength(1);
  });

  it("shows the newest five, then Show all N that opens the rest in place", async () => {
    const { user, router } = renderShell("/", { routes: answering(ITEMS) });

    const list = await region();
    await within(list).findByRole("link", { name: "daily_sales" });
    const names = (): (string | null | undefined)[] =>
      within(list)
        .getAllByRole("row")
        .slice(1)
        .map((row) => within(row).getAllByRole("link")[0]?.textContent);
    expect(names()).toEqual([
      "daily_sales",
      "analytics",
      "gold.station_ranking",
      "not_null_station_id",
      "Query 3f9c2a1b",
    ]);
    expect(within(list).getByText("Newest first · top 5")).toHaveClass("panel-subtitle");
    expect(within(list).getByRole("region", { name: "Needs attention" })).toBeVisible();

    const toggle = within(list).getByRole("button", { name: "Show all 7" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);

    expect(names()).toEqual([
      "daily_sales",
      "analytics",
      "gold.station_ranking",
      "not_null_station_id",
      "Query 3f9c2a1b",
      "sam",
      "worker-2.internal",
    ]);
    expect(within(list).getByRole("link", { name: "sam" })).toHaveFocus();
    const fewer = within(list).getByRole("button", { name: "Show fewer" });
    expect(fewer).toHaveAttribute("aria-expanded", "true");
    expect(fewer.getAttribute("aria-controls")).toBe(
      within(list).getByRole("table").getAttribute("id"),
    );
    expect(router.state.location.pathname).toBe("/");

    await user.click(fewer);
    expect(names()).toHaveLength(5);
    expect(within(list).getByRole("button", { name: "Show all 7" })).toHaveFocus();
  });

  it("moves the focus to the first new row even when it opens nothing", async () => {
    const plain = once("table_late", null, "gold.station_ranking", "gold.station_ranking");
    const { user } = renderShell("/", { routes: answering([...ITEMS.slice(0, 5), plain]) });

    const list = await region();
    const toggle = await within(list).findByRole("button", { name: "Show all 6" });
    expect(toggle).toHaveClass("link-button");
    await user.click(toggle);

    const plainName = list.querySelector("span.row-name");
    expect(plainName).toHaveTextContent("gold.station_ranking");
    expect(plainName?.closest("tr")).toHaveFocus();
  });

  it("says Newest first · top 5 while collapsed and Newest first while expanded", async () => {
    const { user } = renderShell("/", { routes: answering(ITEMS) });

    const list = await region();
    await user.click(await within(list).findByRole("button", { name: "Show all 7" }));
    expect(within(list).getByText("Newest first")).toHaveClass("panel-subtitle");
    expect(within(list).queryByText("Newest first · top 5")).toBeNull();
    await user.click(within(list).getByRole("button", { name: "Show fewer" }));
    expect(within(list).getByText("Newest first · top 5")).toBeVisible();
  });

  it("starts collapsed again after the list dropped to five rows or fewer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let items: object[] = ITEMS;
    const { user } = renderShell("/", {
      routes: {
        "GET /api/v1/home/attention": () => ({ status: 200, body: { items, next_cursor: null } }),
      },
    });

    const list = await region();
    await user.click(await within(list).findByRole("button", { name: "Show all 7" }));
    items = ITEMS.slice(0, 3);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    await waitFor(() => {
      expect(within(list).queryByRole("button", { name: "Show fewer" })).toBeNull();
    });
    items = ITEMS;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(await within(list).findByRole("button", { name: "Show all 7" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(within(list).getAllByRole("row")).toHaveLength(6);
  });

  it("offers no Show all for five rows or fewer", async () => {
    renderShell("/", { routes: answering(ITEMS.slice(0, 5)) });

    const list = await region();
    await within(list).findByRole("link", { name: "daily_sales" });
    expect(within(list).queryByRole("button", { name: /^Show all/ })).toBeNull();
  });

  it("says Show all 50+ when the server cut the list, and where the rest are once expanded", async () => {
    const many = Array.from({ length: 50 }, (_, index) =>
      once("run_failed", "prod", `job_${String(index)}`, `run-${String(index)}`),
    );
    const { user, router } = renderShell("/", { routes: answering(many, true) });

    const list = await region();
    expect(within(list).queryByText("Showing the newest 50.", { exact: false })).toBeNull();
    await user.click(await within(list).findByRole("button", { name: "Show all 50+" }));
    expect(within(list).getAllByRole("row")).toHaveLength(51);
    const note = within(list).getByText("Showing the newest 50.", { exact: false });
    expect(note).toHaveClass("panel-note");
    await user.click(within(note).getByRole("link", { name: "See every failed run" }));
    await waitFor(() => {
      expect(router.state.location.pathname + router.state.location.search).toBe(
        "/jobs/runs?status=failed",
      );
    });
  });

  it.each([
    ["2026-11-17T12:00:00Z", "Failed 3 times since Tuesday"],
    [
      "2026-11-21T09:00:00Z",
      `Failed 3 times since ${new Intl.DateTimeFormat("en", { timeStyle: "short" }).format(new Date("2026-11-21T09:00:00Z"))}`,
    ],
    ["2026-11-10T12:00:00Z", "Failed 3 times since Nov 10, 2026"],
  ])("names a failure in a row with its count and since when (%s)", async (since, line) => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date("2026-11-21T10:00:00Z") });
    renderShell("/", {
      routes: answering([
        { ...once("run_failed", "prod", "nightly_ranking", "run-9"), count: 3, since },
      ]),
    });

    const list = await region();
    const row = (await within(list).findByRole("link", { name: "nightly_ranking" })).closest(
      "tr",
    ) as HTMLElement;
    expect(within(row).getByText(line)).toBeVisible();
  });

  it("polls in the background every 60 s", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { server } = renderShell("/");
    await within(await region()).findByText("Nothing needs your attention.");
    const polls = (): number =>
      server.sent.filter((request) => request.path === "/api/v1/home/attention?limit=50").length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(59_000);
    });
    expect(polls()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(polls()).toBe(2);
    const sent = server.sent.filter(
      (request) => request.path === "/api/v1/home/attention?limit=50",
    );
    expect(sent.every((request) => request.headers["x-lakana-background"] === "1")).toBe(true);
  });
});
