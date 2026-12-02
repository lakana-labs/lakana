/**
 * What happened to a table over time: when each of its inputs last fed it.
 *
 * @packageDocumentation
 */
import { api } from "./client";
import { tableApiPath, type TableRef } from "./table";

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
