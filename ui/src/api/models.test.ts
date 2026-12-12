import { describe, expect, it } from "vitest";

import {
  abTestHistory,
  abTestRuns,
  getAbTest,
  getModel,
  getModelVersion,
  isModel,
  listAbTests,
  listModels,
  listModelVersions,
  listPointers,
  pointerHistory,
} from "./models";

import { readableRoute } from "../test/connections";
import { fakeServer } from "../test/server";

const PAGE = { status: 200, body: { items: [], next_cursor: null } } as const;

describe("models api", () => {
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
});
