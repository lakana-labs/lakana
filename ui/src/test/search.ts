/**
 * What the server answers a search with, for tests: hits of each kind and the kinds' counts,
 * shaped like `SearchHitOut` and `SearchKindsOut`.
 *
 * @packageDocumentation
 */
import { SEARCH_KINDS } from "../api/search";
import type { SearchHitOut, SearchKind, SearchKindOut, SearchKindsOut } from "../api/search";

/**
 * A hit with nothing set but its kind and name.
 *
 * @param kind - The kind.
 * @param name - The display name.
 * @param over - The fields that differ.
 * @returns The hit.
 */
function aHit(kind: SearchKind, name: string, over: Partial<SearchHitOut>): SearchHitOut {
  return {
    kind,
    name,
    matched: "name",
    snippet: null,
    namespace: null,
    table: null,
    table_kind: null,
    model_kind: null,
    column: null,
    column_type: null,
    run_id: null,
    job: null,
    repository: null,
    status: null,
    principal: null,
    principal_type: null,
    language: null,
    translated: false,
    term: null,
    started_at: null,
    ...over,
  };
}

/**
 * A table hit, as the server lists it.
 *
 * @param over - The fields that differ.
 * @returns The hit.
 */
export function aTableHit(over: Partial<SearchHitOut> = {}): SearchHitOut {
  return aHit("table", "gold.station_ranking", {
    namespace: "gold",
    table: "station_ranking",
    table_kind: "TABLE",
    model_kind: "fact",
    ...over,
  });
}

/**
 * A column hit.
 *
 * @param over - The fields that differ.
 * @returns The hit.
 */
export function aColumnHit(over: Partial<SearchHitOut> = {}): SearchHitOut {
  return aHit("column", "gold.station_ranking.station_id", {
    namespace: "gold",
    table: "station_ranking",
    column: "station_id",
    column_type: "BIGINT",
    ...over,
  });
}

/**
 * A run hit.
 *
 * @param over - The fields that differ.
 * @returns The hit.
 */
export function aRunHit(over: Partial<SearchHitOut> = {}): SearchHitOut {
  return aHit("run", "9d1e5c7a-2b4f-4a86-8e03-6f1a7b9c0d25", {
    matched: "job",
    run_id: "9d1e5c7a-2b4f-4a86-8e03-6f1a7b9c0d25",
    job: "nightly_ranking",
    repository: "sales-project",
    status: "SUCCEEDED",
    started_at: "2026-12-03T02:00:04Z",
    ...over,
  });
}

/**
 * A person's hit; a service account is the same with another `principal_type`.
 *
 * @param over - The fields that differ.
 * @returns The hit.
 */
export function aPersonHit(over: Partial<SearchHitOut> = {}): SearchHitOut {
  return aHit("principal", "ada.berg", {
    principal: "ada.berg",
    principal_type: "USER",
    ...over,
  });
}

/**
 * A glossary term's hit.
 *
 * @param over - The fields that differ.
 * @returns The hit.
 */
export function aTermHit(over: Partial<SearchHitOut> = {}): SearchHitOut {
  return aHit("term", "net_revenue", {
    matched: "definition",
    snippet: "Sales after returns and discounts, before tax.",
    repository: "sales-project",
    term: "net_revenue",
    ...over,
  });
}

/**
 * The five kinds of an answer, every one searched and empty unless given.
 *
 * @param over - What differs, by kind.
 * @returns The answer, in the order of every screen.
 */
export function kindsOf(over: Partial<Record<SearchKind, Partial<SearchKindOut>>>): SearchKindsOut {
  return {
    kinds: SEARCH_KINDS.map((kind) => ({
      kind,
      searched: true,
      count: 0,
      capped: false,
      results: [],
      ...over[kind],
    })),
  };
}
