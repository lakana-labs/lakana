/**
 * Stubs for the end-to-end tests of the Glossary: `prod`'s three terms (`net_revenue` with a
 * link to a table that is gone, `gross_revenue`, and `active_customer` whose name holds a hidden
 * character), the terms' text filter, each term's page, and the choices of the language of table
 * and column texts with the person's stored language.
 *
 * @packageDocumentation
 */
import type { Page, Route } from "@playwright/test";

import { ADMIN_WHOAMI } from "./session";

/** A zero-width space in a term's name: the interface shows it as its mark, `U+200B`. */
const HIDDEN_NAME = "Active\u200B customer";

/** The terms of `prod`, as the server lists them. */
const TERMS = [
  {
    key: "net_revenue",
    id: "3f6c2a10-8d4b-4e57-9a31-5b7c0d2e8f14",
    name: "Net revenue",
    definition: "Sales after returns and discounts, before tax.",
    synonyms: ["Net sales"],
    owner: "finance",
    repository: "analytics",
    language: "en",
    links: [
      { table: "gold.sales.fact_sales", column: null, kind: "table", missing: false },
      { table: "gold.sales.fact_sales", column: "amount", kind: "column", missing: false },
      { table: "gold.sales.fact_returns", column: null, kind: "table", missing: true },
    ],
    related: [{ key: "gross_revenue", name: "Gross revenue", missing: false }],
    related_by: [],
  },
  {
    key: "gross_revenue",
    id: "7b2e9d44-1c8a-4f63-b0d5-2a9e4c6f1b37",
    name: "Gross revenue",
    definition: "Sales before returns, discounts and tax.",
    synonyms: [],
    owner: "finance",
    repository: "analytics",
    language: "en",
    links: [],
    related: [],
    related_by: ["net_revenue"],
  },
  {
    key: "active_customer",
    id: "c41d8f02-6a3b-4e19-8d7c-9f0b5a2e3d68",
    name: HIDDEN_NAME,
    definition: "A customer with at least one order in the last 90 days.",
    synonyms: ["Live customer"],
    owner: "marketing",
    repository: "analytics",
    language: "en",
    links: [],
    related: [],
    related_by: [],
  },
];

/** The paths {@link stubGlossary} answers, beside those of `session.ts`. */
export const GLOSSARY_STUBBED = [
  "/api/v1/environments/prod/terms",
  ...TERMS.map((term) => `/api/v1/environments/prod/terms/${term.key}`),
  "/api/v1/environments/prod/terms/no_such_term",
  "/api/v1/tables/languages",
];

/**
 * Whether a term matches a text: in its key, name, synonyms or definition, in any case.
 *
 * @param term - The term.
 * @param q - The text.
 * @returns Whether it matches.
 */
function matches(term: (typeof TERMS)[number], q: string): boolean {
  const needle = q.toLowerCase();
  return [term.key, term.name, term.definition, ...term.synonyms].some((text) =>
    text.toLowerCase().includes(needle),
  );
}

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

/**
 * Answers `prod`'s terms (a list the `q` text filters, and each term's page; any other key is
 * a 404), the languages of the catalog (`en` the main one, `de`, `fr`), and the person's
 * language: a PATCH of `whoami` echoes it, a GET after it says it. Register it after
 * `signInAsAdmin`.
 *
 * @param page - The page.
 * @param stored - The language stored for the person at the start; null for Automatic.
 * @returns The languages the page sent in a PATCH of `whoami`, filled as it sends them.
 */
export async function stubGlossary(
  page: Page,
  stored: string | null = null,
): Promise<(string | null)[]> {
  const saved: (string | null)[] = [];
  let language = stored;
  await page.route(
    (url) => url.pathname === "/api/v1/environments/prod/terms",
    (route) => {
      const q = new URL(route.request().url()).searchParams.get("q") ?? "";
      const items = TERMS.filter((term) => q === "" || matches(term, q));
      return answer(route, { items, next_cursor: null });
    },
  );
  await page.route(
    (url) => url.pathname.startsWith("/api/v1/environments/prod/terms/"),
    (route) => {
      const key = decodeURIComponent(
        new URL(route.request().url()).pathname.split("/").at(-1) ?? "",
      );
      const term = TERMS.find((candidate) => candidate.key === key);
      return term === undefined
        ? answer(route, { code: "not_found", detail: `No term ${key} in prod.` }, 404)
        : answer(route, term);
    },
  );
  await page.route(
    (url) => url.pathname === "/api/v1/tables/languages",
    (route) => answer(route, { main_language: "en", items: ["de", "en", "fr"], next_cursor: null }),
  );
  // The session's own answer of whoami says `language: null`; this one is the person's stored
  // language, which a save changes.
  await page.route(
    (url) => url.pathname === "/api/v1/whoami",
    (route) => {
      const request = route.request();
      if (request.method() === "PATCH") {
        language = (request.postDataJSON() as { language: string | null }).language;
        saved.push(language);
      }
      return answer(route, { ...ADMIN_WHOAMI, language });
    },
  );
  return saved;
}
