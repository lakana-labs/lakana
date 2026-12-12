import { describe, expect, it } from "vitest";

import { currentEnvironment } from "./currentEnvironment";

describe("currentEnvironment", () => {
  it.each([
    ["/", "?env=prod", "prod"],
    ["/jobs", "?environment=dev", "dev"],
    ["/jobs", "?env=prod&environment=dev", "prod"],
    ["/catalog/prod/gold/station_ranking", "", "prod"],
    ["/catalog/prod%20eu/gold/station_ranking/columns", "", "prod eu"],
    ["/catalog/glossary/gold/station_ranking", "", "glossary"],
    ["/catalog/glossary/net_revenue", "?env=prod", "prod"],
    ["/jobs/prod/job/sales-project/nightly", "", "prod"],
    ["/jobs/dev/runs/9d1e5c7a", "", "dev"],
    ["/jobs/dev/versions/abc", "", "dev"],
    ["/queries/prod/runs/42", "", "prod"],
    ["/queries/prod/saved/7", "", "prod"],
    ["/connections/prod/warehouse", "", "prod"],
    ["/models/prod/gold/churn_model", "", "prod"],
    ["/models/dev/gold/churn_model/versions/7", "", "dev"],
    ["/models", "?env=prod", "prod"],
    ["/settings/environments/prod%2Feu", "", "prod/eu"],
    ["/settings/environments/dev/storage", "", "dev"],
  ])("reads %s%s as %s", (pathname, search, expected) => {
    expect(currentEnvironment(pathname, search)).toBe(expected);
  });

  it.each([
    ["/", ""],
    ["/settings/access", ""],
    ["/catalog/glossary/net_revenue", ""],
    ["/catalog", ""],
    ["/jobs/prod/other/x", ""],
    ["/jobs/prod", ""],
    ["/queries/prod/history/1", ""],
    ["/connections/prod", ""],
    ["/models/prod/gold", ""],
    ["/settings/environments", ""],
    ["/catalog/%E0%A4%A/gold/t", ""],
    ["/", "?env="],
  ])("finds none in %s%s", (pathname, search) => {
    expect(currentEnvironment(pathname, search)).toBeNull();
  });
});
