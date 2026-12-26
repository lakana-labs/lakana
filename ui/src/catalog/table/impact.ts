/**
 * What depends on a table or a column, as "If this table changes" and a column's "Used by"
 * show it: which nodes to list, in which group, where each opens, and its name and reason in
 * words.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";

import type { GraphNodeOut, GraphOut } from "../../api";
import type { ImpactReasonCode } from "../../api/table";
import { connectionPath } from "../../connections/paths";
import { jobPath } from "../../jobs/paths";
import { markedName } from "../../shell/VisibleText";
import { splitDotted, tablePath, termPath, type TableTab } from "../paths";
import "./impactStrings";

/** Every reason code the interface words; another one shows the server's English reason. */
const CODES: ReadonlySet<string> = new Set<ImpactReasonCode>([
  "key_column",
  "column_of",
  "references",
  "declared_on",
  "checks_key",
  "measure_on",
  "masks",
  "links",
  "checks_reference",
  "builds",
  "filters",
  "checks",
  "reads",
  "built_from",
  "downstream_of",
  "runs",
]);

/** The tab of its table that holds a node without a page of its own, by its kind. */
const HOLDING_TAB: Readonly<Partial<Record<GraphNodeOut["kind"], TableTab>>> = {
  check: "health",
  reference: "references",
  measure: "columns",
  row_filter: "access",
  column_mask: "access",
};

/**
 * Splits the nodes of an impact answer into what surely depends on the start and what only may
 * use it (`may_use`), each in the server's order. The start, anything else at distance 0 (a
 * column's own table) and the start's own columns (`column_of`, `key_column`) are left out:
 * they are the subject, not what depends on it.
 *
 * @param nodes - The answer's nodes, every page read so far.
 * @returns The two groups.
 */
export function impactGroups(nodes: readonly GraphNodeOut[]): {
  readonly sure: readonly GraphNodeOut[];
  readonly mayUse: readonly GraphNodeOut[];
} {
  const sure: GraphNodeOut[] = [];
  const mayUse: GraphNodeOut[] = [];
  for (const node of nodes) {
    const own = node.reason_code === "column_of" || node.reason_code === "key_column";
    if (node.distance > 0 && !own) {
      (node.may_use === true ? mayUse : sure).push(node);
    }
  }
  return { sure, mayUse };
}

/**
 * The page of a dotted table, on one of its tabs.
 *
 * @param environment - The environment.
 * @param dotted - The table's dotted name; null or undefined for none.
 * @param tab - The tab.
 * @returns The path; null without a name, or for one that cannot be split.
 */
function tableAt(
  environment: string,
  dotted: string | null | undefined,
  tab: TableTab = "overview",
): string | null {
  const place = splitDotted(dotted ?? "");
  return place === null ? null : tablePath(environment, place.namespace, place.name, tab);
}

/**
 * Where a row of the impact list opens: a table's page; a column's table on its Columns tab; a
 * job's, a connection's or a glossary term's page; the Overview of the table an asset builds;
 * and for a check, a reference, a measure, a row filter or a column mask, the tab of its table
 * that holds it.
 *
 * @param node - The node.
 * @param environment - The environment.
 * @param built - The dotted table each asset builds, by the asset's id ({@link builtTables}).
 * @returns The path; null for an asset whose table the answer does not name, a
 *   name that cannot be split into namespace and name, and a kind the interface does not know.
 */
export function impactTarget(
  node: GraphNodeOut,
  environment: string,
  built: ReadonlyMap<string, string>,
): string | null {
  switch (node.kind) {
    case "table":
      return tableAt(environment, node.name);
    case "column":
      return tableAt(environment, splitDotted(node.name)?.namespace, "columns");
    case "job": {
      const repository = node.repository ?? null;
      return repository === null || !node.name.startsWith(`${repository}/`)
        ? null
        : jobPath(environment, repository, node.name.slice(repository.length + 1));
    }
    case "term":
      return termPath(environment, node.name);
    case "connection":
      return connectionPath(environment, node.name);
    case "asset":
      return tableAt(environment, built.get(node.id));
    default: {
      const tab = Object.hasOwn(HOLDING_TAB, node.kind) ? HOLDING_TAB[node.kind] : undefined;
      return tab === undefined ? null : tableAt(environment, node.table, tab);
    }
  }
}

/**
 * The table each asset of an answer builds, from its `builds` edges, which may come on any page.
 *
 * @param nodes - The answer's nodes, every page read so far.
 * @param edges - The answer's edges, every page read so far.
 * @returns The dotted table by the asset's id; an edge to a table not in the answer names none.
 */
export function builtTables(
  nodes: readonly GraphNodeOut[],
  edges: GraphOut["edges"],
): ReadonlyMap<string, string> {
  const tables = new Map(
    nodes.filter((node) => node.kind === "table").map((node) => [node.id, node.name]),
  );
  const built = new Map<string, string>();
  for (const edge of edges) {
    const table = tables.get(edge.target);
    if (edge.kind === "builds" && table !== undefined) {
      built.set(edge.source, table);
    }
  }
  return built;
}

/**
 * A row's name: a row filter or a column mask in words, with the table (and column) it is on;
 * any other node by the name the server gives it.
 *
 * @param t - The translation function.
 * @param node - The node.
 * @returns The name, to show with its invisible characters marked.
 */
export function impactName(t: TFunction, node: GraphNodeOut): string {
  const table = node.table ?? null;
  const column = node.column ?? null;
  if (node.kind === "row_filter" && table !== null) {
    return t("table.impact.rowFilterOn", { table: markedName(table) });
  }
  if (node.kind === "column_mask" && table !== null && column !== null) {
    return t("table.impact.columnMaskOn", {
      table: markedName(table),
      column: markedName(column),
    });
  }
  return node.name;
}

/**
 * Why a node is listed: in words for a code the interface knows, with the name it names; the
 * server's English reason as it came for a code it does not know, which the caller shows through
 * the visible-marks display.
 *
 * @param t - The translation function.
 * @param node - The node.
 * @returns The words, the raw reason, or null when the node carries neither.
 */
export function impactReason(
  t: TFunction,
  node: GraphNodeOut,
): { readonly word: string } | { readonly raw: string } | null {
  const code = node.reason_code ?? null;
  if (code !== null && CODES.has(code)) {
    return {
      word: t(`table.impact.reasons.${code}`, { names: markedName(node.reason_names ?? "") }),
    };
  }
  const raw = node.reason ?? null;
  return raw === null ? null : { raw };
}
