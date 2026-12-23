import { matchPath } from "react-router";
import { describe, expect, it } from "vitest";

import {
  AB_TEST_ROUTE,
  abTestPath,
  COMPARE_ROUTE,
  comparePath,
  MODEL_ROUTE,
  modelPath,
  modelRefOf,
  modelsPath,
  paramOf,
  VERSION_ROUTE,
  versionPath,
} from "./paths";

const REF = { environment: "pr d", namespace: "gold.ml", name: "churn%model" };

/**
 * The parameters the area's route finds in an address, as React Router decodes them.
 *
 * @param pattern - The route below `/models`.
 * @param path - The address.
 * @returns The parameters, or null when the route does not match.
 */
function paramsOf(pattern: string, path: string): Record<string, string | undefined> | null {
  const params = matchPath(`/models/${pattern}`, path)?.params;
  // `matchPath` leaves each part encoded; the router decodes it before `useParams` hands it over.
  return params === undefined
    ? null
    : Object.fromEntries(
        Object.entries(params).map(([key, value]) => [
          key,
          value === undefined ? undefined : decodeURIComponent(value),
        ]),
      );
}

describe("the Models area's addresses", () => {
  it("round-trips a model, a version and a test through the address", () => {
    const model = paramsOf(MODEL_ROUTE, modelPath(REF));
    expect(model === null ? null : modelRefOf(model)).toEqual(REF);
    expect(modelPath(REF)).toBe("/models/pr%20d/gold.ml/churn%25model");
    expect(modelPath(REF, "versions")).toBe("/models/pr%20d/gold.ml/churn%25model/versions");
    expect(modelPath(REF, "overview")).toBe(modelPath(REF));

    const version = paramsOf(VERSION_ROUTE, versionPath(REF, 7));
    expect(version === null ? null : modelRefOf(version)).toEqual(REF);
    expect(version?.["version"]).toBe("7");

    const test = paramsOf(AB_TEST_ROUTE, abTestPath(REF, "retention/jan"));
    expect(test === null ? null : modelRefOf(test)).toEqual(REF);
    expect(test?.["test"]).toBe("retention/jan");
  });

  it("names a version's tabs below its address, the current version too", () => {
    expect(versionPath(REF, 7, "overview")).toBe(versionPath(REF, 7));
    expect(versionPath(REF, 7, "training")).toBe(
      "/models/pr%20d/gold.ml/churn%25model/versions/7/training",
    );
    expect(versionPath(REF, "current", "drift")).toBe(
      "/models/pr%20d/gold.ml/churn%25model/versions/current/drift",
    );
    const tab = paramsOf(`${VERSION_ROUTE}/:tab?`, versionPath(REF, 7, "lineage"));
    expect(tab?.["version"]).toBe("7");
    expect(tab?.["tab"]).toBe("lineage");
  });

  it("names the Compare page with the versions it compares", () => {
    expect(comparePath(REF, [])).toBe("/models/pr%20d/gold.ml/churn%25model/compare");
    expect(comparePath(REF, [3, 5])).toBe(
      "/models/pr%20d/gold.ml/churn%25model/compare?versions=3,5",
    );
    const compare = paramsOf(COMPARE_ROUTE, comparePath(REF, []));
    expect(compare === null ? null : modelRefOf(compare)).toEqual(REF);
  });

  it("puts the list's environment and filters in the query", () => {
    expect(modelsPath(null)).toBe("/models");
    expect(modelsPath("prod")).toBe("/models?env=prod");
    expect(modelsPath("prod", { namespace: "gold", q: "churn model" })).toBe(
      "/models?env=prod&namespace=gold&q=churn+model",
    );
    expect(modelsPath("prod", { namespace: "", q: "" })).toBe("/models?env=prod");
  });

  it("reads a parameter the route does not have as empty", () => {
    expect(modelRefOf({})).toEqual({ environment: "", namespace: "", name: "" });
    expect(paramOf({ version: "5" }, "version")).toBe("5");
    expect(paramOf({}, "test")).toBe("");
  });
});
