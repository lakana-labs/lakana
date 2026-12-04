import { describe, expect, it } from "vitest";

import { kindsOf, aTableHit } from "../test/search";
import { fakeServer } from "../test/server";
import { searchKindPage, searchKinds, SEARCH_KINDS, SEARCH_PAGE } from "./search";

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

  it("lists the kinds in the order of every screen", () => {
    expect(SEARCH_KINDS).toEqual(["table", "column", "run", "principal", "term"]);
    expect(SEARCH_PAGE).toBe(20);
  });

  it("pages one kind from an offset, the next cursor only while there are more", async () => {
    const server = fakeServer({
      [HITS]: (request) => ({
        status: 200,
        body: {
          results: [KIND_HIT],
          limit: 20,
          offset: 0,
          has_more: request.path.includes("offset=0"),
        },
      }),
    });

    const first = await searchKindPage("prod", "station", "table", "0");
    const last = await searchKindPage("prod", "station", "table", "20");

    expect(first).toEqual({ items: [KIND_HIT], nextCursor: "20" });
    expect(last).toEqual({ items: [KIND_HIT], nextCursor: null });
    expect(server.sent.map((request) => request.path)).toEqual([
      "/api/v1/environments/prod/search?q=station&kind=table&offset=0&limit=20",
      "/api/v1/environments/prod/search?q=station&kind=table&offset=20&limit=20",
    ]);
  });

  it("encodes the environment and the text", async () => {
    const server = fakeServer({
      "GET /api/v1/environments/a/b/search/kinds": { status: 200, body: { kinds: [] } },
    });

    await searchKinds("a/b", "50% & more", 5);

    expect(server.sent.map((request) => request.path)).toEqual([
      "/api/v1/environments/a%2Fb/search/kinds?q=50%25+%26+more&per_kind=5",
    ]);
  });

  it("cancels a read when its signal aborts", async () => {
    const server = fakeServer({ [KINDS]: { status: 200, body: { kinds: [] } } });
    const controller = new AbortController();

    await searchKinds("prod", "station", 5, controller.signal);

    expect(server.sent[0]?.signal).toBe(controller.signal);
  });

  it("never asks for a language", async () => {
    const server = fakeServer({
      [KINDS]: { status: 200, body: { kinds: [] } },
      [HITS]: { status: 200, body: { results: [], limit: 20, offset: 0, has_more: false } },
    });

    await searchKinds("prod", "station", 5);
    await searchKindPage("prod", "station", "run", "0");

    expect(server.sent.map((request) => request.path).join("\n")).not.toContain("lang");
  });
});
