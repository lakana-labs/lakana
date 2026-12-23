import { describe, expect, it } from "vitest";

import { MemoryStorage } from "../test/storage";
import { readFilter, writeFilter } from "./remember";

describe("the remembered filter of the Connections list", () => {
  it("keeps the filter per person under lakana.connections.<person>", () => {
    const storage = new MemoryStorage();

    expect(readFilter("kim.lee", storage)).toBeNull();
    writeFilter("kim.lee", "prod", storage);

    expect(readFilter("kim.lee", storage)).toBe("prod");
    expect(readFilter("sam.ortiz", storage)).toBeNull();
    expect(storage.getItem("lakana.connections.kim.lee")).toBe("prod");
  });

  it("forgets the filter for all environments", () => {
    const storage = new MemoryStorage();
    writeFilter("kim.lee", "prod", storage);

    writeFilter("kim.lee", null, storage);

    expect(readFilter("kim.lee", storage)).toBeNull();
  });
});
