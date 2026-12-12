/**
 * The tabs of a version's page, which the area's routes check an address against before the
 * page's code loads.
 *
 * @packageDocumentation
 */
import type { VersionTab } from "./paths";

/** The tabs of a version's page, in the order they are shown. */
export const VERSION_TABS: readonly VersionTab[] = ["overview", "training", "lineage", "drift"];
