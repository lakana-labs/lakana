/**
 * A table's drift profiles: what each snapshot's new rows held, column by column, as drift
 * compares them. The Health tab's full profile of a column reads them.
 *
 * @remarks
 * A snapshot's id is a 64-bit integer, which a JavaScript number would round; these reads keep
 * it as text, every digit as the server sent it, so it names the snapshot it came from.
 * @packageDocumentation
 */
import { api } from "./client";
import { withQuery } from "./manage";
import { type TableRef, tableApiPath } from "./table";

/** One of the most common values of a profiled column. */
export interface TopValueOut {
  /** The value as text, cut to 200 characters. */
  readonly value: string;
  /** Its rows in the sample. */
  readonly count: number;
}

/**
 * The kind of a profiled column. The server may add values: compare, and keep a fallback.
 * Dates are days since 1970-01-01 and timestamps microseconds UTC.
 */
export type ProfileKind = "number" | "date" | "timestamp" | "category" | "other";

/** One column of a profile, as the caller may see it. */
export interface ColumnProfileOut {
  /** The column's name. */
  readonly name: string;
  /** What kind of values it holds. */
  readonly kind: ProfileKind;
  /** Every row the profile read. */
  readonly rows: number;
  /** The null rows; null when hidden. */
  readonly nulls: number | null;
  /** Whether a policy restricted the column when it was profiled, so no values were kept. */
  readonly counts_only: boolean;
  /** The 101 percentiles (0 to 100) of a number, date or timestamp; null when hidden or none. */
  readonly quantiles: readonly number[] | null;
  /** Their mean; null when hidden or none. */
  readonly mean: number | null;
  /** The 20 most common values of a text or boolean with their counts; null when hidden or none. */
  readonly top: readonly TopValueOut[] | null;
  /** The sampled non-null rows outside `top`; null when hidden or none. */
  readonly other: number | null;
  /** The approximate number of distinct values; null when hidden or none. */
  readonly distinct: number | null;
  /** Whether a column mask or a row filter that applies to the reader left out the values. */
  readonly values_hidden: boolean;
}

/** One profile of a table: the rows one snapshot added. */
export interface TableProfileOut {
  /** The snapshot profiled, as text with every digit; null when none is recorded. */
  readonly snapshot_id: string | null;
  /** When the profile was done. */
  readonly profiled_at: string;
  /** The rows profiled; null when the stored profile cannot be read. */
  readonly rows: number | null;
  /** The rows the values come from; null when every row was read. */
  readonly sampled: number | null;
  /** Whether the table's `drift: reference:` time names it, so it is kept past the retention. */
  readonly reference: boolean;
  /** The profiled columns; null in a list. */
  readonly columns: readonly ColumnProfileOut[] | null;
}

/** One page of a table's profiles, newest snapshot first. */
export interface TableProfilePageOut {
  /** The profiles, without their columns. */
  readonly items: readonly TableProfileOut[];
  /** The cursor of the next page; null on the last. */
  readonly next_cursor: string | null;
}

/** The most profiles a page holds. */
const PROFILE_PAGE = 50;

/** What these reads keep whole. */
const EXACT = { exactIntegers: ["snapshot_id"] } as const;

/**
 * Lists a table's profiles, newest snapshot first, without their columns.
 *
 * @param ref - The table.
 * @param cursor - The cursor of the page; none for the first.
 * @returns One page.
 * @throws {ApiError} for a refusal; 403 without the right to read the table, 404 when there is
 *   no such table.
 */
export function listTableProfiles(
  ref: TableRef,
  cursor?: string | null,
): Promise<TableProfilePageOut> {
  const query = new URLSearchParams({ limit: String(PROFILE_PAGE) });
  if (cursor !== undefined && cursor !== null) {
    query.set("cursor", cursor);
  }
  return api.request<TableProfilePageOut>(
    "GET",
    withQuery(tableApiPath(ref, "/profiles"), query),
    undefined,
    EXACT,
  );
}

/**
 * Reads a table's profile of one snapshot, with its columns.
 *
 * @param ref - The table.
 * @param snapshotId - The snapshot, as text with every digit.
 * @returns The profile.
 * @throws {ApiError} for a refusal; 404 (`table_profile_not_found`) when the table has no
 *   profile of the snapshot, such as one the retention removed.
 */
export function getTableProfile(ref: TableRef, snapshotId: string): Promise<TableProfileOut> {
  return api.request<TableProfileOut>(
    "GET",
    tableApiPath(ref, `/profiles/${encodeURIComponent(snapshotId)}`),
    undefined,
    EXACT,
  );
}
