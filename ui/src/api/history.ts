/**
 * What happened to a table over time: when each of its inputs last fed it, every result of each
 * of its checks, and what its health signals recorded.
 *
 * @packageDocumentation
 */
import { api } from "./client";
import { environmentPath, withQuery } from "./manage";
import { type HealthSignalOut, SIGNAL_IDS, tableApiPath, type TableRef } from "./table";

/** One table, view, artifact or connection of a table's run lineage. */
interface RunLineageNodeOut {
  /** Its id: a table's uuid, or a connection's. */
  readonly id: string;
  /** Its dotted name, or a connection's name. */
  readonly name: string;
  /** `TABLE`, `EXTERNAL`, `VIEW`, `ARTIFACT` or `CONNECTION`; null once a table is dropped. */
  readonly kind: string | null;
  /** Whether the table or connection no longer exists. */
  readonly dropped: boolean;
  /** For a connection, its kind (`postgresql`, `s3`, ...); null otherwise. */
  readonly connection_kind?: string | null;
}

/** One edge of a table's run lineage: the latest write in which its source fed its target. */
interface RunLineageEdgeOut {
  /** The source's id. */
  readonly source_id: string;
  /** The target's id. */
  readonly target_id: string;
  /** The query run that wrote it; null for an Arrow write or a view. */
  readonly query_run_id: string | null;
  /**
   * The job run whose task wrote it; null (or absent from an older server) for a write outside a
   * job, one without a query run, or a reader who may not read the environment.
   */
  readonly run_id?: string | null;
  /** When it was written, ISO 8601. */
  readonly created_at: string;
}

/** A table's run lineage (`GET …/tables/{name}/lineage`): the latest write per input. */
export interface RunLineageOut {
  /** The table's id. */
  readonly root_id: string;
  /** Every node the reader may see, the table first. */
  readonly nodes: readonly RunLineageNodeOut[];
  /** One edge per source and target between them. */
  readonly edges: readonly RunLineageEdgeOut[];
  /** How many nodes the reader may not see. */
  readonly hidden_nodes: number;
  /** Whether the server stopped at its most nodes. */
  readonly truncated: boolean;
}

/**
 * Reads what last fed a table, one step up.
 *
 * @param ref - The table.
 * @returns Its run lineage, one step upstream.
 * @throws {ApiError} for a refusal; 404 when there is no table the person may read.
 */
export function getRunLineage(ref: TableRef): Promise<RunLineageOut> {
  return api.request<RunLineageOut>(
    "GET",
    tableApiPath(ref, "/lineage?direction=upstream&depth=1"),
  );
}

/** One result of a check, as the environment's check results list it; the fields the interface reads. */
export interface CheckResultOut {
  /** The run that ran the check. */
  readonly run_id: string;
  /** The check, `<namespace>.<table>/<check>`. */
  readonly name: string;
  /** How it ended: `passed`, `failed`, `warned` or `errored`; a newer server may send another. */
  readonly outcome: string;
  /** How many rows are wrong; null when the check did not count them. */
  readonly failing_rows: number | null;
  /** Why the check could not run; null when it ran. */
  readonly error: string | null;
  /** When it finished, ISO 8601. */
  readonly finished_at: string;
  /** Whether it is a reference check generated from the table's header (absent from an older server). */
  readonly generated?: boolean;
}

/** A page of check results (`GET …/checks`), newest first. */
export interface CheckResultPageOut {
  /** The results of the page. */
  readonly items: readonly CheckResultOut[];
  /** The cursor of the next page; null on the last. */
  readonly next_cursor: string | null;
  /** How many results of the page were left out: reference checks of a table the reader may not read. */
  readonly hidden: number;
}

/** The most results a page of a check's history holds. */
const CHECK_PAGE = 50;

/**
 * Reads one page of a check's results on a table, newest first.
 *
 * @param environment - The environment's name.
 * @param table - The table's dotted name.
 * @param check - The check's name, `<namespace>.<table>/<check>`.
 * @param cursor - The previous page's `next_cursor`; null or absent for the first page.
 * @returns The page.
 * @throws {ApiError} for a refusal; 403 without the right to read the environment, 404 when
 *   there is no such environment.
 */
export function listCheckResults(
  environment: string,
  table: string,
  check: string,
  cursor?: string | null,
): Promise<CheckResultPageOut> {
  const query = new URLSearchParams({ table, check, limit: String(CHECK_PAGE) });
  if (cursor !== undefined && cursor !== null) {
    query.set("cursor", cursor);
  }
  return api.request<CheckResultPageOut>(
    "GET",
    withQuery(environmentPath(environment, "/checks"), query),
  );
}

/** A page of a table's signal history (`GET …/tables/{name}/health/signals`), newest first. */
export interface HealthSignalPageOut {
  /** The observations of the page; their values left out where a mask or a filter hides them. */
  readonly items: readonly HealthSignalOut[];
  /** The cursor of the next page; null on the last. */
  readonly next_cursor: string | null;
}

/** The most observations a page of a table's signal history holds. */
const SIGNAL_PAGE = 50;

/**
 * Reads one page of what a table's health signals recorded over the server's default window
 * (the last 30 days, or the kept period when that is shorter), newest first.
 *
 * @param ref - The table.
 * @param cursor - The previous page's `next_cursor`; null or absent for the first page.
 * @returns The page.
 * @throws {ApiError} for a refusal; 403 without the right to read the table, 404 when there is
 *   no such table.
 */
export function listSignalHistory(
  ref: TableRef,
  cursor?: string | null,
): Promise<HealthSignalPageOut> {
  const query = new URLSearchParams({ limit: String(SIGNAL_PAGE) });
  if (cursor !== undefined && cursor !== null) {
    query.set("cursor", cursor);
  }
  return api.request<HealthSignalPageOut>(
    "GET",
    withQuery(tableApiPath(ref, "/health/signals"), query),
    undefined,
    SIGNAL_IDS,
  );
}
