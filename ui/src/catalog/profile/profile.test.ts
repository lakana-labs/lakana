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
    expect(profileValue("timestamp", micros, "en")).toBe(
      new Intl.DateTimeFormat("en", {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
        timeZoneName: "short",
      }).format(Date.parse("2026-11-12T06:06:00Z")),
    );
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
