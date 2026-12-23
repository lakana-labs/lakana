/**
 * Stubs for the end-to-end tests of the Models area: the environments `dev` and `prod` (protected),
 * the model `gold.churn_model` of `prod` with seven versions (3 the champion, 5 the challenger, 6 a
 * pickle, 2 deleted), its pointers and the champion's moves, the running A/B test
 * `retention_jan` with its history and group sizes, version 7's training record and profile, its
 * drift results of two scoring runs, and what the model feeds. They are the unit tests' fixtures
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
  MODEL_API,
  modelRoutes,
  pageOf,
  VERSIONS,
} from "../src/test/models";
import type { ModelDriftOut } from "../src/api/models";
import type { FakeAnswer } from "../src/test/server";
import { assetNode, graphEdge, graphNode, LINEAGE_PATH } from "../src/test/table";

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
    }),
  )
    .filter(([key]) => key !== "GET /api/v1/tables/tree")
    .map(([key, answer]) => [key.replace(/^GET /u, ""), answer as FakeAnswer]),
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
      return route.fulfill({ status: answer.status, json: answer.body });
    },
  );
  await page.route(
    (url) => url.pathname.startsWith(`${MODEL_API}/`) && !ANSWERS.has(url.pathname),
    (route) =>
      route.fulfill({
        status: 404,
        json: { type: "NotFoundError", detail: "No such page of gold.churn_model in prod." },
      }),
  );
}
