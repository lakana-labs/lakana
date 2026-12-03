import { describe, expect, it } from "vitest";

import { languageName } from "./languageName";

describe("languageName", () => {
  it("names a language in the interface's language", () => {
    expect(languageName("de", "en")).toBe("German");
    expect(languageName("de", "de")).toBe("Deutsch");
  });

  it("returns the tag for one the browser does not know", () => {
    expect(languageName("not a tag!", "en")).toBe("not a tag!");
  });
});
