/**
 * What the server answers the glossary calls with, for tests: a term, a link of a term and a
 * related term, shaped like `TermOut`, `TermLinkOut` and `RelatedTermOut`.
 *
 * @packageDocumentation
 */
import type { RelatedTermOut, TermLinkOut, TermOut } from "../api/glossary";

/**
 * A term, as the server lists it.
 *
 * @param overrides - The fields that differ.
 * @returns The term.
 */
export function aTerm(overrides: Partial<TermOut> = {}): TermOut {
  return {
    key: "net-revenue",
    id: "3f6c2a10-8d4b-4e57-9a31-5b7c0d2e8f14",
    name: "Net revenue",
    definition: "Sales after returns and discounts, before tax.",
    synonyms: ["Net sales"],
    owner: "finance",
    repository: "sales-project",
    language: "en",
    links: [],
    related: [],
    related_by: [],
    ...overrides,
  };
}

/**
 * A link of a term to a column.
 *
 * @param overrides - The fields that differ.
 * @returns The link.
 */
export function aTermLink(overrides: Partial<TermLinkOut> = {}): TermLinkOut {
  return {
    table: "gold.sales.fact_sales",
    column: "net_amount",
    kind: "column",
    missing: false,
    ...overrides,
  };
}

/**
 * A related term.
 *
 * @param overrides - The fields that differ.
 * @returns The related term.
 */
export function aRelatedTerm(overrides: Partial<RelatedTermOut> = {}): RelatedTermOut {
  return { key: "gross-revenue", name: "Gross revenue", missing: false, ...overrides };
}
