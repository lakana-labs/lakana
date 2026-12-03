import { describe, expect, it } from "vitest";

import { MIN_SEARCH, searchPath } from "./searchPath";

describe("searchPath", () => {
  it("writes the text and the environment, encoded", () => {
    expect(searchPath("net revenue/€", "prod env")).toBe(
      "/search?q=net+revenue%2F%E2%82%AC&env=prod+env",
    );
    expect(MIN_SEARCH).toBe(2);
  });

  it("leaves out a missing environment", () => {
    expect(searchPath("station", null)).toBe("/search?q=station");
  });
});
