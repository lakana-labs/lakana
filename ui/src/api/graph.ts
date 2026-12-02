/**
 * The metadata graph's questions beyond lineage: what depends on a node.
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
