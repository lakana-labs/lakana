import { describe, expect, it } from "vitest";

import { deciles, profileValue, shares } from "./profile";

describe("profile", () => {
  it("turns 101 percentiles into deciles", () => {
    const percentiles = Array.from({ length: 101 }, (_, index) => index * 2);

    expect(deciles(percentiles)).toEqual([0, 20, 40, 60, 80, 100, 120, 140, 160, 180, 200]);
    expect(deciles([])).toEqual([]);
    // A shorter list from a newer or older server still gives eleven, nearest first.
    expect(deciles([1, 2, 3])).toEqual([1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3]);
  });

  it("gives each top value its share of the sampled rows, and the rest its own", () => {
    expect(
      shares(
        [
          { value: "SE", count: 600 },
          { value: "NO", count: 300 },
        ],
        100,
      ),
    ).toEqual({
      values: [
        { value: "SE", count: 600, share: 0.6 },
        { value: "NO", count: 300, share: 0.3 },
      ],
      other: { count: 100, share: 0.1 },
    });
    expect(shares([{ value: "SE", count: 5 }], null)).toEqual({
      values: [{ value: "SE", count: 5, share: 1 }],
      other: null,
    });
    expect(shares([], 0)).toEqual({ values: [], other: { count: 0, share: 0 } });
  });

  it("writes dates and timestamps as dates", () => {
    expect(profileValue("date", 19_700, "en")).toBe("Dec 9, 2023");
    const micros = Date.parse("2026-11-12T06:06:00Z") * 1_000;
    // In a zone an hour east of UTC, the time is the zone's own, named, not UTC's. (The space
    // before AM is a narrow one in some ICU versions: any space will do.)
    const at = (zone: string) =>
      profileValue("timestamp", micros, "en", zone).replaceAll(/\s/g, " ");
    expect(at("Europe/Berlin")).toBe("Nov 12, 2026, 7:06 AM GMT+1");
    expect(at("America/New_York")).toBe("Nov 12, 2026, 1:06 AM EST");
    // Outside the years 1 to 9999 there is no date to write: the number shows.
    expect(profileValue("date", 9e9, "en")).toBe("9,000,000,000");
  });

  it("writes numbers for the language, whole ones whole and others to a few places", () => {
    expect(profileValue("number", 12_345_678, "en")).toBe("12,345,678");
    expect(profileValue("number", 42.1234, "en")).toBe("42.12");
    expect(profileValue("number", 0.000_123_4, "en")).toBe("0.000123");
    expect(profileValue("number", 1234.5, "de")).toBe("1.234,5");
    expect(profileValue("ratio", 3, "en")).toBe("3");
  });
});
