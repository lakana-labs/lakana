/**
 * The addresses of Settings › Package indexes and of each index's page.
 *
 * @remarks
 * There is no address to add an index: Add index is a dialog of the list.
 * @packageDocumentation
 */

/** Settings › Package indexes. */
export const PACKAGE_INDEXES_PATH = "/settings/package-indexes";

/**
 * The address of a package index's page.
 *
 * @param name - The index's name.
 * @returns The path, the name encoded.
 */
export function packageIndexPath(name: string): string {
  return `${PACKAGE_INDEXES_PATH}/${encodeURIComponent(name)}`;
}
