/**
 * The calls for an environment's business glossary: its terms, with the tables and columns
 * each one describes.
 *
 * @remarks
 * The interface never sends `lang`: the stored language preference, else the browser's
 * `Accept-Language`, else the instance's main language decides, as the server reads it.
 * @packageDocumentation
 */
import { api } from "./client";
import { type CursorPage, environmentPath, pageQuery, withQuery } from "./manage";

/** A table, column or measure a term points to. */
export interface TermLinkOut {
  /** The dotted table name. */
  readonly table: string;
  /** The column or measure; null for a link to the whole table. */
  readonly column: string | null;
  /** What the link points to. */
  readonly kind: "table" | "column" | "measure";
  /** Whether the table, or the linked column, does not exist (any more). */
  readonly missing: boolean;
}

/** A term another term names as related. */
export interface RelatedTermOut {
  /** The related term's key. */
  readonly key: string;
  /** Its name; null when no such term exists. */
  readonly name: string | null;
  /** Whether no term of that key exists in the environment. */
  readonly missing: boolean;
}

/** A glossary term, with its texts in the reader's language. */
export interface TermOut {
  /** The term's id in the glossary. */
  readonly key: string;
  /** The term's UUID, stable across deploys. */
  readonly id: string;
  /** The term's name. */
  readonly name: string;
  /** What the term means. */
  readonly definition: string;
  /** Other names for the term. */
  readonly synonyms: readonly string[];
  /** Who answers for the definition. */
  readonly owner: string;
  /** The repository whose glossary defines the term. */
  readonly repository: string;
  /** The language of `name` and `definition`. */
  readonly language: string;
  /** What the term points to that the reader may see. */
  readonly links: readonly TermLinkOut[];
  /** The terms this term names as related. */
  readonly related: readonly RelatedTermOut[];
  /** The keys of the terms that name this term as related. */
  readonly related_by: readonly string[];
}

/**
 * Lists one page of an environment's terms, sorted by key.
 *
 * @param environment - The environment.
 * @param q - Only terms whose key, name, synonym or definition contains this text; empty for all.
 * @param cursor - The cursor of the page, or null for the first.
 * @returns The page.
 * @throws {ApiError} for a refusal: 422 for a text the server refuses, 404 for an environment
 *   that does not exist.
 */
export async function listTerms(
  environment: string,
  q: string,
  cursor: string | null,
): Promise<CursorPage<TermOut>> {
  const query = new URLSearchParams();
  if (q !== "") {
    query.set("q", q);
  }
  pageQuery(cursor, query);
  const body = await api.request<{ items: readonly TermOut[]; next_cursor: string | null }>(
    "GET",
    withQuery(environmentPath(environment, "/terms"), query),
  );
  return { items: body.items, nextCursor: body.next_cursor };
}

/**
 * Reads one term.
 *
 * @param environment - The environment.
 * @param key - The term's key.
 * @returns The term.
 * @throws {ApiError} for a refusal; 404 when the term or the environment does not exist, or
 *   the reader may not see the environment.
 */
export function getTerm(environment: string, key: string): Promise<TermOut> {
  return api.request<TermOut>(
    "GET",
    environmentPath(environment, `/terms/${encodeURIComponent(key)}`),
  );
}
