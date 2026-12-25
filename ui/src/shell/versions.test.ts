import i18next from "i18next";
import { describe, expect, it } from "vitest";

import { versionsText } from "./versions";

describe("versionsText", () => {
  it("names what is known and never guesses the rest", () => {
    const text = (engine: string | null, lakana: string | null): string | null =>
      versionsText({ engine_version: engine, lakana_version: lakana }, i18next.t);

    expect(text("2.0.1", "0.26.0")).toBe("DuckDB 2.0.1, Lakana 0.26.0");
    expect(text(null, "0.26.0")).toBe("Lakana 0.26.0");
    expect(text("2.0.1", null)).toBe("DuckDB 2.0.1");
    expect(text(null, null)).toBeNull();
  });
});
