/**
 * Stubs for the end-to-end tests of the Models area: the environments `dev` and `prod` (protected),
 * the model `gold.churn_model` of `prod` with seven versions (3 the champion, 5 the challenger, 6 a
 * pickle, 2 deleted), its pointers and the champion's moves, and the running A/B test
 * `retention_jan` with its history and group sizes. They are the unit tests' fixtures
 * (`src/test/models.ts`), answered like a server would.
 *
 * @packageDocumentation
 */
import type { Page } from "@playwright/test";

import { MODEL_API, modelRoutes, VERSIONS } from "../src/test/models";
import type { FakeAnswer } from "../src/test/server";

import { signInAsAdmin, STUBBED } from "./session";

/** The environment of the model. */
const PROD = "prod";

/** The model, as the list names it. */
const MODEL = "churn_model";

/** The running A/B test. */
export const AB_TEST = "retention_jan";

/** The model's page. */
export const MODEL_PAGE = `/models/${PROD}/gold/${MODEL}`;

/**
 * The fixed answers of the Models area by path: the readable environments, the models of `prod`
 * and everything under `gold.churn_model`, version 6 (a pickle) too. The tree stays `session.ts`'s.
 */
const ANSWERS: ReadonlyMap<string, FakeAnswer> = new Map(
  Object.entries(
    modelRoutes({ [`GET ${MODEL_API}/versions/6`]: { status: 200, body: VERSIONS[1] } }),
  )
    .filter(([key]) => key !== "GET /api/v1/tables/tree")
    .map(([key, answer]) => [key.replace(/^GET /u, ""), answer as FakeAnswer]),
);

/** The paths these stubs answer, beside those of `session.ts`. */
export const MODELS_STUBBED = [...STUBBED, ...ANSWERS.keys()];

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
      const path = new URL(route.request().url()).pathname;
      const answer = ANSWERS.get(path) ?? { status: 200, body: { items: [], next_cursor: null } };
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
