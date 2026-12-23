import { describe, expect, it, vi } from "vitest";

import {
  abTestHistory,
  abTestRuns,
  getAbTest,
  getModel,
  getModelVersion,
  getVersionProfile,
  isModel,
  listAbTests,
  listDrift,
  listModels,
  listModelVersions,
  listPointers,
  pointerHistory,
} from "./models";

import { readableRoute } from "../test/connections";
import { aModel } from "../test/models";
import { fakeServer } from "../test/server";

const PAGE = { status: 200, body: { items: [], next_cursor: null } } as const;

describe("models api", () => {
  it("keeps every digit of the snapshots a version and its drift results read", async () => {
    const answers = [
      '{"version":7,"inputs":[{"parameter":"train","snapshots":{"gold.customers":4589123456789012345,"gold.plans":null},"version":null}]}',
      '{"items":[{"version":7,"snapshots":{"gold.churn_scores":9007199254740993}}],"next_cursor":null}',
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(answers.shift() ?? "{}", { status: 200 }))),
    );
    const ref = { environment: "prod", namespace: "gold", name: "churn_model" };

    const version = await getModelVersion(ref, 7);
    const drift = await listDrift(ref, { version: 7 });

    expect(version.inputs[0]?.snapshots).toEqual({
      "gold.customers": "4589123456789012345",
      "gold.plans": null,
    });
    expect(version.version).toBe(7);
    expect(drift.items[0]?.snapshots).toEqual({ "gold.churn_scores": "9007199254740993" });
  });

  it("asks for a version's profile and a model's drift with their filters", async () => {
    const base = "/api/v1/environments/prod/namespaces/gold/models/churn_model";
    const server = fakeServer({
      [`GET ${base}/versions/7/profile`]: {
        status: 200,
        body: { version: 7, state: "none", profiled_at: null, training_sets: [] },
      },
      [`GET ${base}/versions/current/profile`]: {
        status: 200,
        body: { version: 7, state: "none", profiled_at: null, training_sets: [] },
      },
      [`GET ${base}/drift`]: { status: 200, body: { items: [], next_cursor: "c2" } },
    });
    const ref = { environment: "prod", namespace: "gold", name: "churn_model" };

    await getVersionProfile(ref, 7);
    await getVersionProfile(ref, "current");
    const page = await listDrift(ref, {
      version: 7,
      kind: "feature",
      column: "tenure months",
      state: "fired",
      runId: "9c8b7a6d",
      days: 30,
    });
    await listDrift(ref, {}, "c2", 1000);

    expect(page).toEqual({ items: [], nextCursor: "c2" });
    expect(server.sent.map((request) => request.path)).toEqual([
      `${base}/versions/7/profile`,
      `${base}/versions/current/profile`,
      `${base}/drift?limit=100&version=7&kind=feature&column=tenure+months&state=fired&run_id=9c8b7a6d&days=30`,
      `${base}/drift?limit=1000&cursor=c2`,
    ]);
  });

  it("asks for the models of an environment with its filters", async () => {
    const server = fakeServer({
      "GET /api/v1/environments/prod/models": {
        status: 200,
        body: { items: [], next_cursor: "c2" },
      },
    });

    const page = await listModels("prod", { namespace: "gold", q: "churn", cursor: "c1" });
    await listModels("prod", {});

    expect(page).toEqual({ items: [], nextCursor: "c2" });
    expect(server.sent.map((request) => request.path)).toEqual([
      "/api/v1/environments/prod/models?limit=100&namespace=gold&q=churn&cursor=c1",
      "/api/v1/environments/prod/models?limit=100",
    ]);
  });

  it("encodes every part of a model's path", async () => {
    const base = "/api/v1/environments/pr d/namespaces/a.b/models/x%y";
    const server = fakeServer({
      [`GET ${base}`]: { status: 200, body: {} },
      [`GET ${base}/versions`]: PAGE,
      [`GET ${base}/versions/7`]: { status: 200, body: {} },
      [`GET ${base}/versions/current`]: { status: 200, body: {} },
      [`GET ${base}/pointers`]: PAGE,
      [`GET ${base}/pointers/cham pion/history`]: PAGE,
      [`GET ${base}/ab-tests`]: PAGE,
      [`GET ${base}/ab-tests/a/b`]: { status: 200, body: {} },
      [`GET ${base}/ab-tests/a/b/history`]: PAGE,
      [`GET ${base}/ab-tests/a/b/runs`]: {
        status: 200,
        body: { items: [], next_cursor: null, hidden_tables: 2 },
      },
    });
    const ref = { environment: "pr d", namespace: "a.b", name: "x%y" };

    await getModel(ref);
    await listModelVersions(ref, "n");
    await getModelVersion(ref, 7);
    await getModelVersion(ref, "current");
    await listPointers(ref);
    await pointerHistory(ref, "cham pion", null);
    await listAbTests(ref, null);
    await listAbTests(ref, "n", "running");
    await getAbTest(ref, "a/b");
    await abTestHistory(ref, "a/b", null);
    const runs = await abTestRuns(ref, "a/b", null);

    expect(runs).toEqual({ items: [], nextCursor: null, hiddenTables: 2 });
    const encoded = "/api/v1/environments/pr%20d/namespaces/a.b/models/x%25y";
    expect(server.sent.map((request) => request.path)).toEqual([
      encoded,
      `${encoded}/versions?limit=1000&cursor=n`,
      `${encoded}/versions/7`,
      `${encoded}/versions/current`,
      `${encoded}/pointers?limit=1000`,
      `${encoded}/pointers/cham%20pion/history?limit=100`,
      `${encoded}/ab-tests?limit=100`,
      `${encoded}/ab-tests?limit=100&cursor=n&status=running`,
      `${encoded}/ab-tests/a%2Fb`,
      `${encoded}/ab-tests/a%2Fb/history?limit=100`,
      `${encoded}/ab-tests/a%2Fb/runs?limit=100`,
    ]);
  });

  it("asks nothing of the models list for a name longer than it takes", async () => {
    const server = fakeServer({ "GET /api/v1/environments": readableRoute(["prod"]) });

    expect(await isModel({ environment: "prod", namespace: "ml", name: "m".repeat(253) })).toBe(
      false,
    );
    expect(server.sent.map((request) => request.path)).toEqual(["/api/v1/environments"]);
  });

  describe("whether an artifact is a model", () => {
    const LIST = "/api/v1/environments/prod/models";
    const READS = `${LIST}?limit=1000&namespace=ml&q=ml.churn`;

    /**
     * A page of models of `ml` by name.
     *
     * @param names - The names.
     * @param next - The next cursor.
     * @returns The answer.
     */
    function namesPage(names: readonly string[], next: string | null) {
      return {
        status: 200,
        body: { items: names.map((name) => aModel({ namespace: "ml", name })), next_cursor: next },
      } as const;
    }

    it("reads on past names that sort first by code point until it finds the exact one", async () => {
      const server = fakeServer({
        "GET /api/v1/environments": readableRoute(["prod"]),
        [`GET ${LIST}`]: (request) =>
          request.path.includes("cursor=")
            ? namesPage(["churn", "churn_b"], null)
            : // A page that ends on a name the artifact's begins with: read on.
              namesPage(["CHURN_x", "Churn_a", "a.x.churn", "chur"], "c2"),
      });

      expect(await isModel({ environment: "prod", namespace: "ml", name: "churn" })).toBe(true);
      expect(server.sent.map((request) => request.path)).toEqual([
        "/api/v1/environments",
        READS,
        `${READS}&cursor=c2`,
      ]);
    });

    it("stops once a name sorts past the artifact's, and when the list ends", async () => {
      const past = fakeServer({
        "GET /api/v1/environments": readableRoute(["prod"]),
        [`GET ${LIST}`]: namesPage(["Churn_a", "churn_b"], "c2"),
      });
      expect(await isModel({ environment: "prod", namespace: "ml", name: "churn" })).toBe(false);
      expect(past.sent.map((request) => request.path)).toEqual(["/api/v1/environments", READS]);

      const ended = fakeServer({
        "GET /api/v1/environments": readableRoute(["prod"]),
        [`GET ${LIST}`]: namesPage([], null),
      });
      expect(await isModel({ environment: "prod", namespace: "ml", name: "churn" })).toBe(false);
      expect(ended.sent.map((request) => request.path)).toEqual(["/api/v1/environments", READS]);
    });

    it("sorts by code point, not by UTF-16 unit, and gives up after ten pages", async () => {
      // U+FF21 is one unit above the surrogates by UTF-16 but below U+1F600 by code point.
      const server = fakeServer({
        "GET /api/v1/environments": readableRoute(["prod"]),
        [`GET ${LIST}`]: namesPage(["churn", "churn\u{ff21}"], "again"),
      });
      expect(await isModel({ environment: "prod", namespace: "ml", name: "churn\u{1f600}" })).toBe(
        false,
      );
      expect(server.sent.filter((request) => request.path.startsWith(LIST))).toHaveLength(10);
    });
  });
});
