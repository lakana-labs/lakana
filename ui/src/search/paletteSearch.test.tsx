import { describe, expect, it } from "vitest";

import { aColumnHit, aTableHit, aTermHit, kindsOf } from "../test/search";
import { fakeServer } from "../test/server";
import { findForPalette } from "./paletteSearch";

const PATH = "GET /api/v1/environments/prod/search/kinds";

describe("findForPalette", () => {
  it("orders the groups and leaves out those without a hit or not searched", async () => {
    const server = fakeServer({
      [PATH]: {
        status: 200,
        body: {
          // The server's order is not trusted: the kinds come back in the order of every screen.
          kinds: [
            ...kindsOf({
              term: { count: 1, results: [aTermHit()] },
              column: { count: 1, results: [aColumnHit()] },
              table: { count: 2, results: [aTableHit()] },
              run: { count: 0 },
              principal: { searched: false, count: 0 },
            }).kinds,
          ].reverse(),
        },
      },
    });

    const found = await findForPalette("prod", "sta", new AbortController().signal);

    expect(found.groups.map((group) => group.kind)).toEqual(["table", "column", "term"]);
    expect(found.environment).toBe("prod");
    expect(found.q).toBe("sta");
    expect(server.sent[0]?.path).toBe("/api/v1/environments/prod/search/kinds?q=sta&per_kind=3");
    expect(server.sent[0]?.path).not.toContain("lang");
    expect(server.sent[0]?.signal).toBeDefined();
  });

  it("adds the counts and says when one is capped", async () => {
    fakeServer({
      [PATH]: {
        status: 200,
        body: kindsOf({
          table: { count: 4, results: [aTableHit()] },
          column: { count: 100, capped: true, results: [aColumnHit()] },
        }),
      },
    });

    const found = await findForPalette("prod", "sta", new AbortController().signal);

    expect(found.total).toBe(104);
    expect(found.capped).toBe(true);
  });

  it("is not capped when no kind is", async () => {
    fakeServer({
      [PATH]: {
        status: 200,
        body: kindsOf({ table: { count: 4, results: [aTableHit()] } }),
      },
    });

    const found = await findForPalette("prod", "sta", new AbortController().signal);

    expect(found.capped).toBe(false);
    expect(found.total).toBe(4);
  });
});
