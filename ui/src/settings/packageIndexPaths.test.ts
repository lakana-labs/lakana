import { describe, expect, it } from "vitest";

import { PACKAGE_INDEXES_PATH, packageIndexPath } from "./packageIndexPaths";

describe("packageIndexPath", () => {
  it.each([
    ["team", "/settings/package-indexes/team"],
    ["new", "/settings/package-indexes/new"],
    ["a/b c", "/settings/package-indexes/a%2Fb%20c"],
  ])("gives %s its page's address", (name, path) => {
    expect(packageIndexPath(name)).toBe(path);
  });

  it("puts the list under Settings", () => {
    expect(PACKAGE_INDEXES_PATH).toBe("/settings/package-indexes");
  });
});
