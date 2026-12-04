import { describe, expect, it } from "vitest";

import { aColumnHit, aPersonHit, aRunHit, aTableHit, aTermHit } from "../test/search";
import { hitPath } from "./hitPath";

describe("hitPath", () => {
  it.each([
    ["table", aTableHit(), "/catalog/prod/gold/station_ranking"],
    ["column", aColumnHit(), "/catalog/prod/gold/station_ranking/columns?column=station_id"],
    ["run", aRunHit(), "/jobs/prod/runs/9d1e5c7a-2b4f-4a86-8e03-6f1a7b9c0d25"],
    ["principal", aPersonHit(), "/settings/access/people/ada.berg"],
    ["term", aTermHit(), "/catalog/glossary/net_revenue?env=prod"],
  ])("opens a %s at its page", (_kind, hit, path) => {
    expect(hitPath("prod", hit)).toBe(path);
  });

  it("encodes a term key and keeps an environment named glossary apart", () => {
    expect(hitPath("glossary", aTermHit({ term: "a/b c" }))).toBe(
      "/catalog/glossary/a%2Fb%20c?env=glossary",
    );
    expect(hitPath("glossary", aTableHit())).toBe("/catalog/glossary/gold/station_ranking");
  });

  it("opens a service account at the same people page", () => {
    expect(
      hitPath("prod", aPersonHit({ principal: "etl-bot", principal_type: "SERVICE_ACCOUNT" })),
    ).toBe("/settings/access/people/etl-bot");
  });

  it("gives no path when a field the kind needs is missing", () => {
    expect(hitPath("prod", aTableHit({ namespace: null }))).toBeNull();
    expect(hitPath("prod", aTableHit({ table: null }))).toBeNull();
    expect(hitPath("prod", aColumnHit({ column: null }))).toBeNull();
    expect(hitPath("prod", aColumnHit({ table: null }))).toBeNull();
    expect(hitPath("prod", aRunHit({ run_id: null }))).toBeNull();
    expect(hitPath("prod", aPersonHit({ principal: null }))).toBeNull();
    expect(hitPath("prod", aTermHit({ term: null }))).toBeNull();
  });
});
