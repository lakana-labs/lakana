import { describe, expect, it } from "vitest";

import { kindsOf, aTableHit } from "../test/search";
import { fakeServer } from "../test/server";
import { searchKindPage, searchKinds } from "./search";

const KINDS = "GET /api/v1/environments/prod/search/kinds";
const HITS = "GET /api/v1/environments/prod/search";
const KIND_HIT = {
  kind: "table",
  name: "gold.station_ranking",
  matched: "name",
  snippet: null,
  namespace: "gold",
  table: "station_ranking",
  table_kind: "TABLE",
  model_kind: null,
  column: null,
  column_type: null,
  run_id: null,
  job: null,
  repository: null,
  status: null,
  principal: null,
  principal_type: null,
  language: null,
  translated: false,
  term: null,
  started_at: null,
};

describe("search calls", () => {
  it("reads the kinds with the text and the hits per kind", async () => {
    const answer = kindsOf({ table: { count: 1, results: [aTableHit()] } });
    const server = fakeServer({ [KINDS]: { status: 200, body: answer } });

    const kinds = await searchKinds("prod", "station", 5);

    expect(kinds).toEqual(answer);
    expect(server.sent.map((request) => request.path)).toEqual([
      "/api/v1/environments/prod/search/kinds?q=station&per_kind=5",
    ]);
  });

  it("pages one kind by the cursor", async () => {
    const server = fakeServer({
      [HITS]: (request) => ({
        status: 200,
        body: [KIND_HIT],
        next: request.path.includes("cursor=") ? undefined : "c1",
      }),
    });

    const first = await searchKindPage("prod", "station", "table", null);
    const last = await searchKindPage("prod", "station", "table", first.nextCursor);

    expect(first).toEqual({ items: [KIND_HIT], nextCursor: "c1" });
    expect(last).toEqual({ items: [KIND_HIT], nextCursor: null });
    expect(server.sent.map((request) => request.path)).toEqual([
      "/api/v1/environments/prod/search?q=station&kind=table&limit=20",
      "/api/v1/environments/prod/search?q=station&kind=table&limit=20&cursor=c1",
    ]);
  });

  it("encodes the environment and the text", async () => {
    const server = fakeServer({
      "GET /api/v1/environments/a/b/search/kinds": {
        status: 200,
        body: { items: [], next_cursor: null },
      },
    });

    await searchKinds("a/b", "50% & more", 5);

    expect(server.sent.map((request) => request.path)).toEqual([
      "/api/v1/environments/a%2Fb/search/kinds?q=50%25+%26+more&per_kind=5",
    ]);
  });

  it("cancels a read when its signal aborts", async () => {
    const server = fakeServer({ [KINDS]: { status: 200, body: { items: [], next_cursor: null } } });
    const controller = new AbortController();

    await searchKinds("prod", "station", 5, controller.signal);

    expect(server.sent[0]?.signal).toBe(controller.signal);
  });

  it("never asks for a language", async () => {
    const server = fakeServer({
      [KINDS]: { status: 200, body: { items: [], next_cursor: null } },
      [HITS]: { status: 200, body: { items: [], next_cursor: null } },
    });

    await searchKinds("prod", "station", 5);
    await searchKindPage("prod", "station", "run", null);

    expect(server.sent.map((request) => request.path).join("\n")).not.toContain("lang");
  });
});
