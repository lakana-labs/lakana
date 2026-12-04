import { describe, expect, it } from "vitest";

import {
  ARTIFACT_TABS,
  catalogPath,
  columnPath,
  glossaryPath,
  splitDotted,
  TABLE_TABS,
  tablePath,
  tabsFor,
  termPath,
} from "./paths";
import { DEFAULT_VIEW } from "./view";

describe("catalog paths", () => {
  it("links the list with what differs from the defaults", () => {
    expect(catalogPath(DEFAULT_VIEW)).toBe("/catalog");
    expect(catalogPath({ ...DEFAULT_VIEW, environment: "prod", namespace: "gold" })).toBe(
      "/catalog?env=prod&ns=gold",
    );
  });

  it("builds the glossary's and a term's addresses, encoded", () => {
    expect(glossaryPath("prod")).toBe("/catalog?env=prod&view=glossary");
    expect(glossaryPath("my env&x")).toBe("/catalog?env=my+env%26x&view=glossary");
    expect(termPath("prod", "net-revenue")).toBe("/catalog/glossary/net-revenue?env=prod");
    expect(termPath("my env", "a/b c")).toBe("/catalog/glossary/a%2Fb%20c?env=my%20env");
  });

  it("links a table by environment, dotted namespace and name", () => {
    expect(tablePath("prod", "gold.sales", "fact_sales")).toBe(
      "/catalog/prod/gold.sales/fact_sales",
    );
  });

  it("encodes what a path segment cannot hold", () => {
    expect(tablePath("prod", "gold", "a/b")).toBe("/catalog/prod/gold/a%2Fb");
    expect(tablePath("prod", "gold", "50%")).toBe("/catalog/prod/gold/50%25");
  });

  it("builds a column's address on the Columns tab, encoded", () => {
    expect(columnPath("prod", "gold", "station_ranking", "station_id")).toBe(
      "/catalog/prod/gold/station_ranking/columns?column=station_id",
    );
    expect(columnPath("my env", "gold.sales", "a/b", 'net / gross & "eur"')).toBe(
      "/catalog/my%20env/gold.sales/a%2Fb/columns?column=net%20%2F%20gross%20%26%20%22eur%22",
    );
  });

  it("links each tab of a table", () => {
    expect(tablePath("prod", "gold.sales", "fact_sales", "columns")).toBe(
      "/catalog/prod/gold.sales/fact_sales/columns",
    );
    expect(tablePath("prod", "gold.sales", "fact_sales", "preview")).toBe(
      "/catalog/prod/gold.sales/fact_sales/preview",
    );
    expect(tablePath("prod", "gold.sales", "fact_sales", "overview")).toBe(
      "/catalog/prod/gold.sales/fact_sales",
    );
  });

  it("has Lineage, Health and Access after Preview", () => {
    expect(TABLE_TABS).toEqual([
      "overview",
      "columns",
      "preview",
      "lineage",
      "references",
      "health",
      "access",
    ]);
    expect(tablePath("prod", "gold.sales", "fact_sales", "lineage")).toBe(
      "/catalog/prod/gold.sales/fact_sales/lineage",
    );
    expect(tablePath("prod", "gold.sales", "fact_sales", "health")).toBe(
      "/catalog/prod/gold.sales/fact_sales/health",
    );
    expect(tablePath("prod", "gold.sales", "fact_sales", "access")).toBe(
      "/catalog/prod/gold.sales/fact_sales/access",
    );
  });

  it("gives an artifact Overview, Versions, Lineage and Access, and a table its seven tabs", () => {
    expect(tabsFor("ARTIFACT")).toEqual(["overview", "versions", "lineage", "access"]);
    expect(ARTIFACT_TABS).toBe(tabsFor("ARTIFACT"));
    for (const kind of ["TABLE", "EXTERNAL", "VIEW"] as const) {
      expect(tabsFor(kind)).toBe(TABLE_TABS);
    }
    expect(tablePath("prod", "ml", "model", "versions")).toBe("/catalog/prod/ml/model/versions");
  });

  it("splits a dotted reference at its last dot", () => {
    expect(splitDotted("gold.sales.fact_sales")).toEqual({
      namespace: "gold.sales",
      name: "fact_sales",
    });
    expect(splitDotted("gold.station_ranking")).toEqual({
      namespace: "gold",
      name: "station_ranking",
    });
    expect(splitDotted("x")).toBeNull();
    expect(splitDotted(".x")).toBeNull();
    expect(splitDotted("x.")).toBeNull();
  });
});
