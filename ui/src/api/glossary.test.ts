import { describe, expect, it } from "vitest";

import { getTerm, listTerms } from "./glossary";

import { aTerm } from "../test/glossary";
import { fakeServer, withoutSessionReads } from "../test/server";

const TERMS = "/api/v1/environments/prod/terms";

describe("glossary api", () => {
  it("lists one page of terms, with the search text and cursor", async () => {
    const term = aTerm();
    const server = fakeServer({
      [`GET ${TERMS}`]: { status: 200, body: { items: [term], next_cursor: "c2" } },
    });

    const page = await listTerms("prod", "net sales", "c1");

    expect(page).toEqual({ items: [term], nextCursor: "c2" });
    const [request] = withoutSessionReads(server);
    const url = new URL(request?.path ?? "", "http://x");
    expect(request?.method).toBe("GET");
    expect(url.pathname).toBe(TERMS);
    expect(Object.fromEntries(url.searchParams)).toEqual({
      q: "net sales",
      cursor: "c1",
      limit: "100",
    });
  });

  it("leaves out an empty search text", async () => {
    const server = fakeServer({
      [`GET ${TERMS}`]: { status: 200, body: { items: [], next_cursor: null } },
    });

    expect(await listTerms("prod", "", null)).toEqual({ items: [], nextCursor: null });

    expect(withoutSessionReads(server)[0]?.path).toBe(`${TERMS}?limit=100`);
  });

  it("reads one term, its key encoded", async () => {
    const term = aTerm({ key: "a/b c" });
    const server = fakeServer({
      [`GET ${TERMS}/a/b c`]: { status: 200, body: term },
    });

    expect(await getTerm("prod", "a/b c")).toEqual(term);

    expect(withoutSessionReads(server)[0]?.path).toBe(`${TERMS}/a%2Fb%20c`);
  });

  it("encodes the environment too", async () => {
    const server = fakeServer({
      "GET /api/v1/environments/my env/terms/x": { status: 200, body: aTerm() },
    });

    await getTerm("my env", "x");

    expect(withoutSessionReads(server)[0]?.path).toBe("/api/v1/environments/my%20env/terms/x");
  });

  it("never asks for a language", async () => {
    const server = fakeServer({
      [`GET ${TERMS}`]: { status: 200, body: { items: [], next_cursor: null } },
      [`GET ${TERMS}/x`]: { status: 200, body: aTerm() },
    });

    await listTerms("prod", "revenue", "c1");
    await getTerm("prod", "x");

    for (const request of withoutSessionReads(server)) {
      expect(request.path).not.toContain("lang");
    }
  });
});
