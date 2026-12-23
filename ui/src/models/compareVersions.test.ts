import { describe, expect, it } from "vitest";

import { aVersion } from "../test/models";
import { parseVersions, sideBySide } from "./compareVersions";

describe("sideBySide", () => {
  it("puts metrics and params in first-seen order, a missing one as null", () => {
    const columns = sideBySide([
      aVersion(3, { metrics: { auc: 0.84, recall: 0.5 }, params: { depth: 6, rate: 0.1 } }),
      aVersion(5, { metrics: { auc: 0.87, log_loss: 0.3 }, params: { depth: 6, rate: 0.05 } }),
    ]);
    expect(columns.versions).toEqual([3, 5]);
    expect(columns.metrics).toEqual([
      { name: "auc", values: [0.84, 0.87] },
      { name: "recall", values: [0.5, null] },
      { name: "log_loss", values: [null, 0.3] },
    ]);
    expect(columns.params).toEqual([
      { name: "depth", values: ["6", "6"], differs: false },
      { name: "rate", values: ["0.1", "0.05"], differs: true },
    ]);
  });

  it("counts a param one version did not log as differing", () => {
    const columns = sideBySide([
      aVersion(3, { params: { depth: 6 } }),
      aVersion(5, { params: {} }),
    ]);
    expect(columns.params).toEqual([{ name: "depth", values: ["6", null], differs: true }]);
  });
});

describe("parseVersions", () => {
  it("reads distinct positive numbers in their order", () => {
    expect(parseVersions("5,3")).toEqual([5, 3]);
    expect(parseVersions("5,5,3")).toEqual([5, 3]);
  });

  it("refuses what is not a list of version numbers", () => {
    expect(parseVersions("")).toBeNull();
    expect(parseVersions("3,x")).toBeNull();
    expect(parseVersions("0,3")).toBeNull();
    expect(parseVersions("3,,5")).toBeNull();
    expect(parseVersions("99999999999,3")).toBeNull();
  });
});
