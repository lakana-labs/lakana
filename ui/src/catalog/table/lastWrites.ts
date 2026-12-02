/**
 * When each input of a table last fed it, keyed as the lineage drawing names its nodes.
 *
 * @packageDocumentation
 */
import type { RunLineageOut } from "../../api/history";

/** The latest write in which an input fed the table. */
export interface LastWrite {
  /** When, ISO 8601. */
  readonly at: string;
  /** The job run whose task wrote it; null when none is known or the reader may not see it. */
  readonly runId: string | null;
}

/**
 * Indexes a table's run lineage by the graph's node ids: `table:<id>` for a table that fed it,
 * `connection:<name>` for a connection. Only the edges into the table itself count; an edge
 * whose source the answer does not name is left out.
 *
 * @param lineage - The table's run lineage.
 * @returns The latest write of each input, by its node id in the lineage graph.
 */
export function lastWrites(lineage: RunLineageOut): ReadonlyMap<string, LastWrite> {
  const nodes = new Map(lineage.nodes.map((node) => [node.id, node]));
  const writes = new Map<string, LastWrite>();
  for (const edge of lineage.edges) {
    const source = nodes.get(edge.source_id);
    if (edge.target_id !== lineage.root_id || source === undefined) {
      continue;
    }
    const key = source.kind === "CONNECTION" ? `connection:${source.name}` : `table:${source.id}`;
    writes.set(key, { at: edge.created_at, runId: edge.run_id ?? null });
  }
  return writes;
}
