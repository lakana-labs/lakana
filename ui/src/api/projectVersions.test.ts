import { describe, expect, it } from "vitest";

import { getProjectVersion, getVersionSource } from "./projectVersions";

import { aProjectVersion, aVersionAsset, aVersionCheck, DEPLOY_VERSION } from "../test/jobs";
import { fakeServer, withoutSessionReads } from "../test/server";

const VERSION_PATH = `/api/v1/environments/prod/project-versions/${DEPLOY_VERSION}`;

describe("project versions", () => {
  it("reads a version without its SQL", async () => {
    const version = aProjectVersion();
    const server = fakeServer({ [`GET ${VERSION_PATH}`]: { status: 200, body: version } });

    await expect(getProjectVersion("prod", DEPLOY_VERSION)).resolves.toEqual(version);
    expect(withoutSessionReads(server).map((request) => request.path)).toEqual([
      `${VERSION_PATH}?sql=false`,
    ]);
  });

  it("encodes the environment and the id", async () => {
    const server = fakeServer({
      "GET /api/v1/environments/a b/project-versions/x/y": { status: 200, body: aProjectVersion() },
    });

    await getProjectVersion("a b", "x/y");
    expect(withoutSessionReads(server).map((request) => request.path)).toEqual([
      "/api/v1/environments/a%20b/project-versions/x%2Fy?sql=false",
    ]);
  });

  it("reads one asset's source", async () => {
    const asset = aVersionAsset({ table: "gold.sales.fact sales", sql: "SELECT 1" });
    const server = fakeServer({
      [`GET ${VERSION_PATH}`]: {
        status: 200,
        body: aProjectVersion({ manifest: { assets: [aVersionAsset(), asset], checks: [] } }),
      },
    });

    await expect(
      getVersionSource("prod", DEPLOY_VERSION, {
        kind: "asset",
        name: "gold.sales.fact sales",
      }),
    ).resolves.toEqual(asset);
    expect(withoutSessionReads(server).map((request) => request.path)).toEqual([
      `${VERSION_PATH}?asset=gold.sales.fact+sales`,
    ]);
  });

  it("reads one check's source", async () => {
    const check = aVersionCheck({ name: "amount_positive", sql: "SELECT * WHERE amount <= 0" });
    const server = fakeServer({
      [`GET ${VERSION_PATH}`]: {
        status: 200,
        body: aProjectVersion({ manifest: { assets: [], checks: [check] } }),
      },
    });

    await expect(
      getVersionSource("prod", DEPLOY_VERSION, { kind: "check", name: "amount_positive" }),
    ).resolves.toEqual(check);
    expect(withoutSessionReads(server).map((request) => request.path)).toEqual([
      `${VERSION_PATH}?check=amount_positive`,
    ]);
  });

  it("finds the entry asked for in the answer", async () => {
    // Matched as the server matches: the exact name, the first of two of the same name, and an
    // asset by its table, never a check of the same name.
    const first = aVersionCheck({ name: "fresh", table: "gold.sales.fact_sales", sql: "SELECT 1" });
    const second = aVersionCheck({ name: "fresh", table: "gold.sales.dim_store", sql: "SELECT 2" });
    const asset = aVersionAsset({ table: "fresh", sql: "SELECT 3" });
    fakeServer({
      [`GET ${VERSION_PATH}`]: {
        status: 200,
        body: aProjectVersion({
          manifest: {
            assets: [aVersionAsset({ table: "Fresh" }), asset],
            checks: [aVersionCheck({ name: "Fresh" }), first, second],
          },
        }),
      },
    });

    await expect(
      getVersionSource("prod", DEPLOY_VERSION, { kind: "check", name: "fresh" }),
    ).resolves.toEqual(first);
    await expect(
      getVersionSource("prod", DEPLOY_VERSION, { kind: "asset", name: "fresh" }),
    ).resolves.toEqual(asset);
  });

  it("says the version has no such entry when the answer lacks it", async () => {
    fakeServer({
      [`GET ${VERSION_PATH}`]: { status: 200, body: aProjectVersion({ manifest: {} }) },
    });

    await expect(
      getVersionSource("prod", DEPLOY_VERSION, { kind: "check", name: "gone" }),
    ).rejects.toMatchObject({ status: 404 });
    await expect(
      getVersionSource("prod", DEPLOY_VERSION, { kind: "asset", name: "gone" }),
    ).rejects.toMatchObject({ status: 404 });
  });
});
