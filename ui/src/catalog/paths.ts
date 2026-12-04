/**
 * The addresses of the catalog's screens.
 *
 * @packageDocumentation
 */
import type { TableOut } from "../api";
import { DEFAULT_VIEW, viewSearch } from "./view";
import type { CatalogView } from "./view";

/**
 * The address of the list in a view.
 *
 * @param view - The view.
 * @returns The path with its query.
 */
export function catalogPath(view: CatalogView): string {
  return `/catalog${viewSearch(view)}`;
}

/**
 * The address of an environment's glossary in the Catalog.
 *
 * @param environment - The environment's name.
 * @returns The path with its query.
 */
export function glossaryPath(environment: string): string {
  return catalogPath({ ...DEFAULT_VIEW, environment, view: "glossary" });
}

/**
 * The address of one glossary term's page.
 *
 * No address under `/catalog/<env>/…` is free of a table's (`/catalog/<env>/<namespace>/<table>`,
 * and names are free text, so `glossary` could be an environment), so a term lives under
 * `/catalog/glossary/<key>`: two segments after `/catalog` are never a table's address.
 *
 * @param environment - The environment's name.
 * @param key - The term's key.
 * @returns The path with its query, each part encoded.
 */
export function termPath(environment: string, key: string): string {
  return `/catalog/glossary/${encodeURIComponent(key)}?env=${encodeURIComponent(environment)}`;
}

/** The tabs of a table's page, and of an artifact's, which shows it at the same address. */
export type TableTab =
  "overview" | "columns" | "preview" | "lineage" | "references" | "health" | "access" | "versions";

/** Every tab, in the order they are shown. */
export const TABLE_TABS: readonly TableTab[] = [
  "overview",
  "columns",
  "preview",
  "lineage",
  "references",
  "health",
  "access",
];

/** The tabs of an artifact's page, in the order they are shown: it holds files, not rows. */
export const ARTIFACT_TABS: readonly TableTab[] = ["overview", "versions", "lineage", "access"];

/**
 * The tabs of an entry of the Catalog, by its kind.
 *
 * @param kind - What the entry is.
 * @returns The artifact's tabs for an artifact ({@link ARTIFACT_TABS}), else the table's.
 */
export function tabsFor(kind: TableOut["kind"]): readonly TableTab[] {
  return kind === "ARTIFACT" ? ARTIFACT_TABS : TABLE_TABS;
}

/**
 * The address of one table, or of one of its tabs.
 *
 * @param environment - The environment's name.
 * @param namespace - The dotted namespace.
 * @param name - The table's name.
 * @param tab - The tab; Overview, which has no suffix, by default.
 * @returns The path, each part encoded.
 */
export function tablePath(
  environment: string,
  namespace: string,
  name: string,
  tab: TableTab = "overview",
): string {
  const table = `/catalog/${[environment, namespace, name].map(encodeURIComponent).join("/")}`;
  return tab === "overview" ? table : `${table}/${tab}`;
}

/**
 * Splits a dotted table reference at its last dot.
 *
 * @param dotted - A reference such as `gold.sales.fact_sales`.
 * @returns The namespace and the name; null when there is no dot or either part is empty.
 */
export function splitDotted(dotted: string): { namespace: string; name: string } | null {
  const dot = dotted.lastIndexOf(".");
  if (dot <= 0 || dot === dotted.length - 1) {
    return null;
  }
  return { namespace: dotted.slice(0, dot), name: dotted.slice(dot + 1) };
}

/**
 * The address of one column: its table's Columns tab, with the column marked.
 *
 * @param environment - The environment's name.
 * @param namespace - The dotted namespace.
 * @param name - The table's name.
 * @param column - The column's name.
 * @returns The path with its query, each part encoded.
 */
export function columnPath(
  environment: string,
  namespace: string,
  name: string,
  column: string,
): string {
  return `${tablePath(environment, namespace, name, "columns")}?column=${encodeURIComponent(column)}`;
}
