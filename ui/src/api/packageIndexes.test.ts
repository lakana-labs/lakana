import { describe, expect, it } from "vitest";

import {
  createPackageIndex,
  deletePackageIndex,
  getPackageIndex,
  listPackageIndexes,
  updatePackageIndex,
} from "./packageIndexes";

import { anIndex } from "../test/packageIndexes";
import { freshSession } from "../test/access";
import { fakeServer, withoutSessionReads } from "../test/server";

/**
 * The requests as `METHOD path`.
 *
 * @param server - The fake server.
 * @returns The calls.
 */
const calls = (server: ReturnType<typeof fakeServer>): string[] =>
  server.sent.map((request) => `${request.method} ${request.path}`);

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

  it("asks for the touch before adding an index, leaving out an empty secret", async () => {
    const open = anIndex({ name: "open", credential_secret: null, credential_environments: [] });
    const team = anIndex();
    const server = fakeServer({
      "GET /api/v1/sign-in/session": freshSession(),
      "POST /api/v1/package-indexes": { status: 201, body: open },
    });

    await expect(
      createPackageIndex({ name: "open", url: open.url, credential_secret: null }),
    ).resolves.toEqual(open);
    server.route({ "POST /api/v1/package-indexes": { status: 201, body: team } });
    await createPackageIndex({ name: "team", url: team.url, credential_secret: "team-index" });

    expect(calls(server)).toEqual([
      "GET /api/v1/sign-in/session",
      "POST /api/v1/package-indexes",
      "GET /api/v1/sign-in/session",
      "POST /api/v1/package-indexes",
    ]);
    expect(server.sent[1]?.body).toStrictEqual({ name: "open", url: open.url });
    expect(server.sent[3]?.body).toStrictEqual({
      name: "team",
      url: team.url,
      credential_secret: "team-index",
    });
  });

  it("asks for the touch before changing one, sending only what changed", async () => {
    const index = anIndex({ name: "a/b", credential_secret: null });
    const server = fakeServer({
      "GET /api/v1/sign-in/session": freshSession(),
      "PATCH /api/v1/package-indexes/a/b": { status: 200, body: index },
    });

    await expect(updatePackageIndex("a/b", { credential_secret: null })).resolves.toEqual(index);

    expect(calls(server)).toEqual([
      "GET /api/v1/sign-in/session",
      "PATCH /api/v1/package-indexes/a%2Fb",
    ]);
    expect(server.sent[1]?.body).toStrictEqual({ credential_secret: null });
  });

  it("removes one without the touch", async () => {
    const server = fakeServer({ "DELETE /api/v1/package-indexes/a/b": { status: 204 } });

    await expect(deletePackageIndex("a/b")).resolves.toBeUndefined();

    expect(calls(server)).toEqual(["DELETE /api/v1/package-indexes/a%2Fb"]);
  });
});
