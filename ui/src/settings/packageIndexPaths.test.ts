import { describe, expect, it } from "vitest";

import { packageIndexPath } from "./packageIndexPaths";

describe("packageIndexPath", () => {
  it.each([
    ["team", "/settings/package-indexes/team"],
    ["new", "/settings/package-indexes/new"],
    ["a/b c", "/settings/package-indexes/a%2Fb%20c"],
  ])("gives %s its page's address", (name, path) => {
    expect(packageIndexPath(name)).toBe(path);
  });
});
