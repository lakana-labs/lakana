/**
 * Stubs for the end-to-end tests of the Models area: the environments `dev` and `prod` (protected),
 * the model `gold.churn_model` of `prod` with seven versions (3 the champion, 5 the challenger, 6 a
 * pickle, 2 deleted), its pointers and the champion's moves, the running A/B test
 * `retention_jan` with its history and group sizes, version 7's training record and profile, its
 * drift results of two scoring runs, what the model feeds, and its two comparison tables
 * (`gold.churn_comparison`, Champion against Challenger, and `gold.churn_ab_result`, the arms of
 * the test) with their previews. They are the unit tests' fixtures
 * (`src/test/models.ts`), answered like a server would.
 *
 * @packageDocumentation
 */
import type { Page } from "@playwright/test";

import {
  aDriftResult,
  ARTIFACT_API,
  artifactVersion,
  EARLIER_RUN,
  GROUP_ROWS,
  GROUPS,
  METRIC_ROWS,
  METRICS,
  MODEL_API,
  modelRoutes,
  pageOf,
  VERSIONS,
} from "../src/test/models";
import type { ModelDriftOut } from "../src/api/models";
import type { FakeAnswer } from "../src/test/server";
import { assetNode, graphEdge, graphNode, LINEAGE_PATH, queryStatus } from "../src/test/table";

import { listPage } from "./listPage";
import { signInAsAdmin, STUBBED } from "./session";

/** The environment of the model. */
const PROD = "prod";

/** The model, as the list names it. */
const MODEL = "churn_model";

/** The running A/B test. */
export const AB_TEST = "retention_jan";

/** The model's page. */
export const MODEL_PAGE = `/models/${PROD}/gold/${MODEL}`;

/** Version 7's page: trained, profiled and scored. */
export const VERSION_PAGE = `${MODEL_PAGE}/versions/7`;

/** Version 7's drift results: the newest run (one feature fired) and the run before. */
const DRIFT = pageOf([
  aDriftResult(),
  aDriftResult({
    id: "d2",
    column: "plan",
    state: "fired",
    observed: {
      measure: "psi",
      psi: 0.31,
      null_rate: 0,
      rows: 48_000,
      nulls: 0,
      top: "yearly",
      share: 0.52,
    },
    band: {
      threshold: 0.2,
      null_rate: 0,
      null_rate_shift: 0.1,
      top: "monthly",
      share: 0.7,
      reference: "training",
    },
    alert:
      "gold.churn_model version 7: feature plan drifted (PSI 0.31 against 0.20); its most common value is yearly at 52.0 %, usually monthly at 70.0 %. Check the scoring set customers.",
  }),
  aDriftResult({
    id: "d3",
    kind: "prediction",
    column: "churn_probability",
    segment: { horizon: 3 },
    scoring_set: null,
  }),
  aDriftResult({ id: "d4", run_id: EARLIER_RUN, observed_at: "2026-12-10T05:00:00Z" }),
]);

/** What the model feeds: the scoring asset that writes `gold.churn_scores`. */
const FEEDS = (() => {
  const model = graphNode("table", "gold.churn_model", 0, { table_type: "artifact" });
  const scorer = assetNode("gold.churn_scores", 1);
  const scores = graphNode("table", "gold.churn_scores", 1);
  return {
    status: 200,
    body: {
      nodes: [model, scorer, scores],
      edges: [graphEdge("reads", scorer, model), graphEdge("builds", scorer, scores)],
      next_cursor: null,
    },
  };
})();

/** The tables of `gold` the comparisons' previews read. */
const TABLES = `/api/v1/environments/${PROD}/namespaces/gold/tables`;

/** The queries of `prod`. */
const QUERIES = `/api/v1/environments/${PROD}/queries`;

/**
 * The answers of one comparison table's preview: its queued run, the run's state and its rows.
 *
 * @param table - The table's name in `gold`.
 * @param id - The preview's query id.
 * @param rows - The rows.
 * @returns The answers by path.
 */
function previewOf(table: string, id: string, rows: unknown): [string, FakeAnswer][] {
  return [
    [`${TABLES}/${table}/preview`, { status: 202, body: { query_id: id } }],
    [`${QUERIES}/${id}`, { status: 200, body: queryStatus("SUCCEEDED", { query_id: id }) }],
    [`${QUERIES}/${id}/result`, { status: 200, body: rows }],
  ];
}

/**
 * The fixed answers of the Models area by path: the readable environments, the models of `prod`
 * and everything under `gold.churn_model`, version 6 (a pickle) too, version 7's drift (narrowed by
 * `driftAnswer`) and what the model feeds. The tree stays `session.ts`'s.
 */
const ANSWERS: ReadonlyMap<string, FakeAnswer> = new Map(
  Object.entries(
    modelRoutes({
      [`GET ${MODEL_API}/versions/6`]: { status: 200, body: VERSIONS[1] },
      [`GET ${ARTIFACT_API}/versions/6`]: artifactVersion(6),
      [`GET ${MODEL_API}/drift`]: DRIFT,
      [`GET ${LINEAGE_PATH}`]: FEEDS,
      [`GET ${MODEL_API}/comparisons`]: {
        status: 200,
        body: { items: [GROUPS, METRICS], next_cursor: null, truncated: false },
      },
    }),
  )
    .filter(([key]) => key !== "GET /api/v1/tables/tree")
    .map(([key, answer]): [string, FakeAnswer] => [key.replace(/^GET /u, ""), answer as FakeAnswer])
    .concat(
      previewOf("churn_comparison", "6c1f8d2b-4e3a-4f7b-8c9d-0a1b2c3d4e5f", METRIC_ROWS),
      previewOf("churn_ab_result", "7d2a9e3c-5f4b-4a8c-9d0e-1b2c3d4e5f6a", GROUP_ROWS),
    ),
);

/** The paths these stubs answer, beside those of `session.ts`. */
export const MODELS_STUBBED = [...STUBBED, ...ANSWERS.keys()];

/**
 * Version 7's drift results that match the filter, as the server narrows them: by run, column,
 * kind and state (the version and the window take every stubbed result).
 *
 * @param query - The request's query.
 * @returns The answer.
 */
function driftAnswer(query: URLSearchParams): FakeAnswer {
  const filters: [string, keyof ModelDriftOut][] = [
    ["run_id", "run_id"],
    ["column", "column"],
    ["kind", "kind"],
    ["state", "state"],
  ];
  const items = (DRIFT.body as { items: ModelDriftOut[] }).items.filter((result) =>
    filters.every(([name, key]) => !query.has(name) || result[key] === query.get(name)),
  );
  return { status: 200, body: { items, next_cursor: null } };
}

/**
 * Signs in as an administrator and answers the Models area's reads of `prod/gold.churn_model`.
 * A model of `dev`, or any other path under the model, is answered with an empty list or a 404.
 *
 * @param page - The page.
 */
export async function stubModels(page: Page): Promise<void> {
  await signInAsAdmin(page);
  await page.route(
    (url) =>
      ANSWERS.has(url.pathname) || /^\/api\/v1\/environments\/[^/]+\/models$/u.test(url.pathname),
    (route) => {
      const url = new URL(route.request().url());
      const answer =
        url.pathname === `${MODEL_API}/drift`
          ? driftAnswer(url.searchParams)
          : (ANSWERS.get(url.pathname) ?? { status: 200, body: { items: [], next_cursor: null } });
      // The fixtures it shares with the unit tests write a list as its entries.
      const json: unknown = Array.isArray(answer.body) ? listPage(answer.body) : answer.body;
      return route.fulfill({ status: answer.status, json });
    },
  );
  await page.route(
    (url) => url.pathname.startsWith(`${MODEL_API}/`) && !ANSWERS.has(url.pathname),
    (route) =>
      route.fulfill({
        status: 404,
        json: { code: "not_found", detail: "No such page of gold.churn_model in prod." },
      }),
  );
}
