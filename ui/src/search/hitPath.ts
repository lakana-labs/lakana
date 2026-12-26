/**
 * Where a search hit leads.
 *
 * @packageDocumentation
 */
import { personPath } from "../access/personPath";
import type { SearchHitOut } from "../api/search";
import { columnPath, tablePath, termPath } from "../catalog/paths";
import { jobRunPath } from "../jobs/paths";

/**
 * The address of the object a hit names. A person and a service account both open their page in
 * Settings › Access › People.
 *
 * @param environment - The environment searched.
 * @param hit - The hit.
 * @returns The path, or null when a field its kind needs is missing: the row then names an
 *   object with no page to open.
 */
export function hitPath(environment: string, hit: SearchHitOut): string | null {
  switch (hit.kind) {
    case "table":
      return hit.namespace === null || hit.table === null
        ? null
        : tablePath(environment, hit.namespace, hit.table);
    case "column":
      return hit.namespace === null || hit.table === null || hit.column === null
        ? null
        : columnPath(environment, hit.namespace, hit.table, hit.column);
    case "run":
      return hit.run_id === null ? null : jobRunPath(environment, hit.run_id);
    case "principal":
      return hit.principal === null ? null : personPath(hit.principal);
    case "term":
      return hit.term === null ? null : termPath(environment, hit.term);
    default:
      return null;
  }
}
