/**
 * The addresses of the Models area: the list, a model's tabs, a version, an A/B test and Compare.
 *
 * @packageDocumentation
 */
import type { ModelRef } from "../api/models";

/** The tabs of a model's page. */
export type ModelTab = "overview" | "versions" | "ab-tests";

/** The tabs of a version's page. */
export type VersionTab = "overview" | "training" | "lineage" | "drift";

/** The route of a model's page below `/models`; its tab is the optional last part. */
export const MODEL_ROUTE = ":environment/:namespace/:name";

/** The route of a version's page below `/models`; its tab is the optional part after it. */
export const VERSION_ROUTE = `${MODEL_ROUTE}/versions/:version`;

/** The route of a model's Compare page below `/models`. */
export const COMPARE_ROUTE = `${MODEL_ROUTE}/compare`;

/** The route of an A/B test's page below `/models`. */
export const AB_TEST_ROUTE = `${MODEL_ROUTE}/ab-tests/:test`;

/**
 * The address of the Models list.
 *
 * @param environment - The environment; null while none is chosen.
 * @param filter - The namespace and the text searched for; an empty one is left out.
 * @param filter.namespace - Only this dotted namespace.
 * @param filter.q - Only models whose name holds this text.
 * @returns The path with its query.
 */
export function modelsPath(
  environment: string | null,
  filter: { readonly namespace?: string; readonly q?: string } = {},
): string {
  const query = new URLSearchParams();
  if (environment !== null) {
    query.set("env", environment);
  }
  if (filter.namespace !== undefined && filter.namespace !== "") {
    query.set("namespace", filter.namespace);
  }
  if (filter.q !== undefined && filter.q !== "") {
    query.set("q", filter.q);
  }
  const search = query.toString();
  return search === "" ? "/models" : `/models?${search}`;
}

/**
 * The address of a model's page.
 *
 * @param ref - The model.
 * @param tab - The tab; Overview, the page's own address, by default.
 * @returns The path, each part encoded.
 */
export function modelPath(ref: ModelRef, tab: ModelTab = "overview"): string {
  const base = `/models/${encodeURIComponent(ref.environment)}/${encodeURIComponent(ref.namespace)}/${encodeURIComponent(ref.name)}`;
  return tab === "overview" ? base : `${base}/${tab}`;
}

/**
 * The address of a model version's page.
 *
 * @param ref - The model.
 * @param version - The version's number, or `current` for the highest live one.
 * @param tab - The tab; Overview, the page's own address, by default.
 * @returns The path.
 */
export function versionPath(
  ref: ModelRef,
  version: number | "current",
  tab: VersionTab = "overview",
): string {
  const base = `${modelPath(ref)}/versions/${String(version)}`;
  return tab === "overview" ? base : `${base}/${tab}`;
}

/**
 * The address of an A/B test's page.
 *
 * @param ref - The model.
 * @param test - The test's name.
 * @returns The path, the name encoded.
 */
export function abTestPath(ref: ModelRef, test: string): string {
  return `${modelPath(ref)}/ab-tests/${encodeURIComponent(test)}`;
}

/**
 * The address of a model's Compare page.
 *
 * @param ref - The model.
 * @param versions - The versions to put side by side; none compares the champion and the
 *   challenger.
 * @returns The path, with `versions` when there are any.
 */
export function comparePath(ref: ModelRef, versions: readonly number[]): string {
  const base = `${modelPath(ref)}/compare`;
  return versions.length === 0 ? base : `${base}?versions=${versions.join(",")}`;
}

/**
 * The model an address names, from the parameters of one of the area's routes.
 *
 * @param params - The route's parameters, decoded.
 * @returns The model.
 */
export function modelRefOf(params: Readonly<Record<string, string | undefined>>): ModelRef {
  return {
    environment: paramOf(params, "environment"),
    namespace: paramOf(params, "namespace"),
    name: paramOf(params, "name"),
  };
}

/**
 * One parameter of an address, decoded; empty when the route has none of that name.
 *
 * @param params - The route's parameters.
 * @param name - The parameter.
 * @returns Its value.
 */
export function paramOf(
  params: Readonly<Record<string, string | undefined>>,
  name: string,
): string {
  return params[name] ?? "";
}
