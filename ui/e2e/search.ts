/**
 * Stubs for the end-to-end tests of search: what `prod` finds for a text starting `sta` (two
 * tables, a hundred columns of which the first is one found by a German description, a run
 * started two hours ago and one that has not started, a person and a service account, a term),
 * the pages of the columns, a text with nothing, a text the server refuses, the environments
 * `prod` and `dev` (which finds nothing), and the page of the term the hit opens.
 *
 * @packageDocumentation
 */
import type { Page, Route } from "@playwright/test";

import type { SearchHitOut, SearchKind, SearchKindOut, SearchKindsOut } from "../src/api/search";
import { stubNow } from "./clock";
import { listPage } from "./listPage";

/** The kinds in the order of every screen. */
const KINDS: readonly SearchKind[] = ["table", "column", "run", "principal", "term"];

/** How many hits the server counts for the columns: its limit, where the count stops. */
const COLUMNS = 100;

/** The paths {@link stubSearch} answers, beside those of `session.ts`. */
export const SEARCH_STUBBED = [
  "/api/v1/environments/prod/search/kinds",
  "/api/v1/environments/prod/search",
  "/api/v1/environments/dev/search/kinds",
  "/api/v1/environments/dev/search",
  "/api/v1/environments/prod/terms/weather_station",
];

/** The text a search finds nothing for. */
export const NOTHING = "qq";

/**
 * A hit with only its kind and name; a kind's fields are given.
 *
 * @param kind - The kind.
 * @param name - The display name.
 * @param over - The fields the kind has.
 * @returns The hit.
 */
function hit(kind: SearchKind, name: string, over: Partial<SearchHitOut>): SearchHitOut {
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

/** The columns of `prod` the text finds, best first. */
const COLUMN_HITS: readonly SearchHitOut[] = [
  hit("column", "gold.sales.fact_sales.store_id", {
    matched: "description",
    snippet: "Schlüssel der Station, an der verkauft wurde",
    translated: true,
    language: "de",
    namespace: "gold.sales",
    table: "fact_sales",
    column: "store_id",
    column_type: "BIGINT",
  }),
  hit("column", "gold.station_ranking.station_id", {
    namespace: "gold",
    table: "station_ranking",
    column: "station_id",
    column_type: "BIGINT",
  }),
  hit("column", "silver.station_status.station_id", {
    namespace: "silver",
    table: "station_status",
    column: "station_id",
    column_type: "BIGINT",
  }),
  hit("column", "silver.station_status.status", {
    namespace: "silver",
    table: "station_status",
    column: "status",
    column_type: "VARCHAR",
  }),
  ...Array.from({ length: COLUMNS - 4 }, (_, n) =>
    hit("column", `gold.station_metrics.station_metric_${String(n + 1).padStart(2, "0")}`, {
      namespace: "gold",
      table: "station_metrics",
      column: `station_metric_${String(n + 1).padStart(2, "0")}`,
      column_type: "DOUBLE",
    }),
  ),
];

/**
 * What `prod` finds for the text, a kind at a time, as `GET …/search/kinds` answers it.
 *
 * @param perKind - How many hits of each kind to read.
 * @returns The kinds.
 */
function prodKinds(perKind: number): SearchKindsOut {
  // A little over two hours, since the page reads the time a moment before the stub does.
  const twoHoursAgo = new Date(stubNow() - 125 * 60_000).toISOString();
  const found: Record<SearchKind, Partial<SearchKindOut>> = {
    table: {
      count: 2,
      results: [
        hit("table", "gold.station_ranking", {
          namespace: "gold",
          table: "station_ranking",
          table_kind: "TABLE",
          model_kind: "fact",
        }),
        hit("table", "silver.station_status", {
          namespace: "silver",
          table: "station_status",
          table_kind: "TABLE",
        }),
      ],
    },
    column: { count: COLUMNS, capped: true, results: COLUMN_HITS },
    run: {
      count: 2,
      results: [
        hit("run", "9d1e5c7a-2b4f-4a86-8e03-6f1a7b9c0d25", {
          matched: "job",
          run_id: "9d1e5c7a-2b4f-4a86-8e03-6f1a7b9c0d25",
          job: "station_ranking_daily",
          repository: "weather-project",
          status: "succeeded",
          started_at: twoHoursAgo,
        }),
        hit("run", "c4b8e2f1-7a35-4d09-b6c2-0e9d1f3a5b78", {
          matched: "repository",
          run_id: "c4b8e2f1-7a35-4d09-b6c2-0e9d1f3a5b78",
          repository: "stations-project",
          status: "queued",
        }),
      ],
    },
    principal: {
      count: 2,
      results: [
        hit("principal", "stan.berg", { principal: "stan.berg", principal_type: "USER" }),
        hit("principal", "station-loader", {
          principal: "station-loader",
          principal_type: "SERVICE_ACCOUNT",
        }),
      ],
    },
    term: {
      count: 1,
      results: [
        hit("term", "weather_station", {
          matched: "synonym",
          snippet: "Station",
          repository: "weather-project",
          term: "weather_station",
        }),
      ],
    },
  };
  return {
    items: KINDS.map((kind) => {
      const group = found[kind];
      return {
        kind,
        searched: true,
        count: 0,
        capped: false,
        ...group,
        results: (group.results ?? []).slice(0, perKind),
      };
    }),
  };
}

/**
 * The answer when nothing matches: every kind is searched and holds nothing.
 *
 * @returns The kinds.
 */
function nothingKinds(): SearchKindsOut {
  return {
    items: KINDS.map((kind) => ({ kind, searched: true, count: 0, capped: false, results: [] })),
  };
}

/** The term the hit opens. */
const WEATHER_STATION = {
  key: "weather_station",
  id: "5e2a7c91-3b64-4d08-a1f7-8c0d9e4b2a63",
  name: "Weather station",
  definition: "A site that measures temperature, wind and rain on the hour.",
  synonyms: ["Station"],
  owner: "meteorology",
  repository: "weather-project",
  language: "en",
  links: [],
  related: [],
  related_by: [],
};

/** The environments the person may search. */
const ENVIRONMENTS = ["prod", "dev"].map((name) => ({
  name,
  storage_root: `s3://lakana-${name}/warehouse`,
  storage_secret_ref: null,
  is_protected: name === "prod",
  properties: {},
  retention_days: null,
  deleted_at: null,
  purge_after: null,
}));

/**
 * Fulfils a route with JSON.
 *
 * @param route - The route.
 * @param json - The body.
 * @param status - The status.
 * @returns When fulfilled.
 */
function answer(route: Route, json: unknown, status = 200): Promise<void> {
  return route.fulfill({ status, json });
}

/** The server's refusal of a text with a control character. */
const REFUSED = { detail: "The search text may not contain control characters." };

/**
 * Answers the search of `prod` (the kinds, and one kind's pages), the search of `dev` (which finds
 * nothing), the environments `prod` and `dev` and the page of the term the search finds. Register
 * it after `signInAsAdmin`.
 *
 * @param page - The page.
 */
export async function stubSearch(page: Page): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/v1/environments",
    (route) => answer(route, listPage(ENVIRONMENTS)),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/environments/prod/search/kinds",
    (route) => {
      const query = new URL(route.request().url()).searchParams;
      const q = query.get("q") ?? "";
      if (q.includes("\u0000")) {
        return answer(route, REFUSED, 422);
      }
      return answer(
        route,
        q.startsWith(NOTHING) ? nothingKinds() : prodKinds(Number(query.get("per_kind") ?? "5")),
      );
    },
  );
  await page.route(
    (url) => url.pathname === "/api/v1/environments/prod/search",
    (route) => {
      const query = new URL(route.request().url()).searchParams;
      const from = Number(query.get("cursor") ?? "0");
      const end = from + Number(query.get("limit") ?? "20");
      return answer(
        route,
        listPage(COLUMN_HITS.slice(from, end), end < COLUMNS ? String(end) : null),
      );
    },
  );
  await page.route(
    (url) => url.pathname.startsWith("/api/v1/environments/dev/search"),
    (route) => answer(route, nothingKinds()),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/environments/prod/terms/weather_station",
    (route) => answer(route, WEATHER_STATION),
  );
}
