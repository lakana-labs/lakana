import { describe, expect, it } from "vitest";

import { MemoryStorage } from "../test/storage";
import { readEnvironment, readFilter, writeEnvironment, writeFilter } from "./remember";

describe("the remembered choices of the Queries screen", () => {
  it("keeps the environment under lakana.queries.environment", () => {
    const storage = new MemoryStorage();

    expect(readEnvironment(storage)).toBeNull();
    writeEnvironment("prod", storage);

    expect(readEnvironment(storage)).toBe("prod");
    expect(storage.getItem("lakana.queries.environment")).toBe("prod");
  });

  it("keeps the filter under lakana.queries.filter, and all environments as none", () => {
    const storage = new MemoryStorage();

    writeFilter("dev", storage);
    expect(readFilter(storage)).toBe("dev");
    expect(storage.getItem("lakana.queries.filter")).toBe("dev");

    writeFilter(null, storage);
    expect(readFilter(storage)).toBeNull();
    expect(storage.getItem("lakana.queries.filter")).toBeNull();
  });
});
