import { describe, expect, it } from "vitest";

import { getPackageIndex, listPackageIndexes } from "./packageIndexes";

import { anIndex } from "../test/packageIndexes";
import { fakeServer, withoutSessionReads } from "../test/server";

describe("package indexes", () => {
  it("lists the package indexes", async () => {
    const team = anIndex();
    const server = fakeServer({ "GET /api/v1/package-indexes": { status: 200, body: [team] } });

    await expect(listPackageIndexes()).resolves.toEqual([team]);
    expect(withoutSessionReads(server).map((request) => request.path)).toEqual([
      "/api/v1/package-indexes",
    ]);
  });

  it("reads one index, its name encoded", async () => {
    const index = anIndex({ name: "a/b c" });
    const server = fakeServer({
      "GET /api/v1/package-indexes/a/b c": { status: 200, body: index },
    });

    await expect(getPackageIndex("a/b c")).resolves.toEqual(index);
    expect(withoutSessionReads(server).map((request) => request.path)).toEqual([
      "/api/v1/package-indexes/a%2Fb%20c",
    ]);
  });
});
