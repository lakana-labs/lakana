/**
 * The metadata graph's questions beyond lineage: what depends on a node, and how two tables join.
 *
 * @packageDocumentation
 */
import { api } from "./client";
import type { GraphOut } from "./table";

/**
 * Reads what may change when a node changes, one page at a time: for a table, its columns, the
 * references, checks, measures, masks, row filters and terms on it, the asset that builds it,
 * everything downstream and the jobs that run any asset listed. Each node but the start carries
 * its reason.
 *
 * @param environment - The environment's name.
 * @param node - The start's node id, such as `table:<uuid>`.
 * @param cursor - Where the page starts, from the previous page's `next_cursor`; the first page
 *   without it.
 * @returns The page.
 * @throws {ApiError} for a refusal; 404 for a node the person may not see, 503 when the walk ran
 *   past its time.
 */
export function getImpact(
  environment: string,
  node: string,
  cursor: string | null = null,
): Promise<GraphOut> {
  const query = new URLSearchParams({ node });
  if (cursor !== null) {
    query.set("cursor", cursor);
  }
  return api.request<GraphOut>(
    "GET",
    `/api/v1/environments/${encodeURIComponent(environment)}/graph/impact?${query.toString()}`,
  );
}

/** One step of a join path: the reference it follows, either way, and the columns to join on. */
export interface JoinStepOut {
  /** The reference it follows (`reference:<uuid>`). */
  readonly reference: string;
  /** The table it leaves (`table:<uuid>`). */
  readonly from_table: string;
  /** That table's dotted name. */
  readonly from_name: string;
  /** The table it reaches (`table:<uuid>`). */
  readonly to_table: string;
  /** That table's dotted name. */
  readonly to_name: string;
  /** The columns of the table it leaves to join on. */
  readonly from_columns: readonly string[];
  /** The columns of the table it reaches that they equal, in the same order. */
  readonly to_columns: readonly string[];
  /** `many_to_one` along the reference, from the table that declares it; `one_to_many` against it. */
  readonly direction: "many_to_one" | "one_to_many";
  /** True for a `one_to_many` step: each row of the table it leaves may meet many rows. */
  readonly fans_out: boolean;
  /** The declared kind of the table it leaves, such as `fact` or `dimension`. */
  readonly from_model_kind: string | null;
  /** That table's grain, in the reader's language. */
  readonly from_grain: string | null;
  /** The declared kind of the table it reaches. */
  readonly to_model_kind: string | null;
  /** That table's grain, in the reader's language. */
  readonly to_grain: string | null;
}

/** How two tables join: every shortest declared path the person may see, at most 10. */
export interface JoinPathsOut {
  /** The paths, each its steps in order; empty when there is none. */
  readonly paths: readonly { readonly steps: readonly JoinStepOut[] }[];
  /** The server's English sentence for why there is no path; never shown. */
  readonly reason: string | null;
  /** Whether more paths of the same length exist than were sent. */
  readonly more_paths: boolean;
}

/**
 * Reads how one table joins to another: every path of the fewest steps over declared references
 * (at most 4 steps, at most 10 paths). A path through a table the person may not see is never
 * returned.
 *
 * @param environment - The environment's name.
 * @param from - The table to start from: its node id, such as `table:<uuid>`, or its dotted name.
 * @param to - The table to reach, named the same way.
 * @returns The paths, or none with the reason.
 * @throws {ApiError} for a refusal; 404 for a table the person may not see or that does not
 *   exist, 422 for something that is not a table or the same table twice, 503 when the walk ran
 *   past its time.
 */
export function getJoinPaths(environment: string, from: string, to: string): Promise<JoinPathsOut> {
  const query = new URLSearchParams({ from, to });
  return api.request<JoinPathsOut>(
    "GET",
    `/api/v1/environments/${encodeURIComponent(environment)}/graph/join-path?${query.toString()}`,
  );
}
