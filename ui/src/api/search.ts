/**
 * The calls of the search: the hits of every kind in one answer, and one kind a page at a time.
 *
 * @remarks
 * The interface never sends `lang`: the stored language preference, else the browser's
 * `Accept-Language`, else the instance's main language decides, as the server reads it.
 * @packageDocumentation
 */
import { api } from "./client";
import { type CursorPage, environmentPath, withQuery } from "./manage";

/** What a search finds. */
export type SearchKind = "table" | "column" | "run" | "principal" | "term";

/** Every kind, in the order every screen shows them. */
export const SEARCH_KINDS: readonly SearchKind[] = ["table", "column", "run", "principal", "term"];

/** One search hit; the fields a kind does not have are null. */
export interface SearchHitOut {
  /** What was found. */
  readonly kind: SearchKind;
  /** A display name: the dotted table or column, the run id, the principal's name, the term's key. */
  readonly name: string;
  /** The field that matched. */
  readonly matched:
    | "name"
    | "label"
    | "description"
    | "grain"
    | "measure"
    | "id"
    | "job"
    | "repository"
    | "synonym"
    | "definition"
    | "term";
  /** At most 160 characters of the text around the hit. */
  readonly snippet: string | null;
  /** For a table or column, its dotted namespace. */
  readonly namespace: string | null;
  /** For a table or column, the table's name. */
  readonly table: string | null;
  /** For a table, `TABLE`, `EXTERNAL`, `VIEW` or `ARTIFACT`. */
  readonly table_kind: string | null;
  /** For a table whose header declares one, its model kind. */
  readonly model_kind: string | null;
  /** For a column, its name. */
  readonly column: string | null;
  /** For a column, its type. */
  readonly column_type: string | null;
  /** For a run, its id. */
  readonly run_id: string | null;
  /** For a run, its job, if it has one. */
  readonly job: string | null;
  /** For a run or a term, its repository. */
  readonly repository: string | null;
  /** For a run, its status. */
  readonly status: string | null;
  /** For a principal, its name. */
  readonly principal: string | null;
  /** For a principal, `USER` or `SERVICE_ACCOUNT`. */
  readonly principal_type: string | null;
  /** The language of the text that matched, when a translation or another language matched. */
  readonly language: string | null;
  /** Whether the text that matched is a translation. */
  readonly translated: boolean;
  /** For a term, its key; for a table or column found by a term, that term's key. */
  readonly term: string | null;
  /** For a run, when it started; null before it starts and for other kinds. */
  readonly started_at: string | null;
}

/** The hits of one kind. */
export interface SearchKindOut {
  /** The kind. */
  readonly kind: SearchKind;
  /** Whether the reader may search this kind; a kind they may not is left out of every screen. */
  readonly searched: boolean;
  /** How many hits the reader may read, at most 100. */
  readonly count: number;
  /** Whether the count means "at least": more matched, or the search stopped at its limit. */
  readonly capped: boolean;
  /** The first hits, best first. */
  readonly results: readonly SearchHitOut[];
}

/** The hits of every kind. */
export interface SearchKindsOut {
  /** Every kind, in the order of {@link SEARCH_KINDS}. */
  readonly kinds: readonly SearchKindOut[];
}

/** How many hits a page of one kind holds. */
export const SEARCH_PAGE = 20;

/**
 * Counts the hits of every kind and reads the first of each.
 *
 * @param environment - The environment.
 * @param q - The text to find.
 * @param perKind - How many hits of each kind to read.
 * @param signal - Cancels the read once a newer text is typed.
 * @returns The kinds.
 * @throws {ApiError} for a refusal: 422 for a text the server refuses, 404 for an environment
 *   that does not exist.
 */
export function searchKinds(
  environment: string,
  q: string,
  perKind: number,
  signal?: AbortSignal,
): Promise<SearchKindsOut> {
  const query = new URLSearchParams({ q, per_kind: String(perKind) });
  return api.request<SearchKindsOut>(
    "GET",
    withQuery(environmentPath(environment, "/search/kinds"), query),
    undefined,
    { signal },
  );
}

/**
 * Reads one page of one kind's hits.
 *
 * @param environment - The environment.
 * @param q - The text to find.
 * @param kind - The kind.
 * @param cursor - Where the page starts: the offset, as digits; `"0"` for the first.
 * @returns The page; its cursor is the next offset while more hits follow.
 * @throws {ApiError} for a refusal: 422 for a text the server refuses, 404 for an environment
 *   that does not exist.
 */
export async function searchKindPage(
  environment: string,
  q: string,
  kind: SearchKind,
  cursor: string,
): Promise<CursorPage<SearchHitOut>> {
  const offset = Number(cursor);
  const query = new URLSearchParams({
    q,
    kind,
    offset: String(offset),
    limit: String(SEARCH_PAGE),
  });
  const body = await api.request<{ results: readonly SearchHitOut[]; has_more: boolean }>(
    "GET",
    withQuery(environmentPath(environment, "/search"), query),
  );
  return { items: body.results, nextCursor: body.has_more ? String(offset + SEARCH_PAGE) : null };
}
