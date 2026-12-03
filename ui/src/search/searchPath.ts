/**
 * The address of the search page.
 *
 * @packageDocumentation
 */

/** The fewest characters a search needs: a shorter text searches nothing, in the page and the palette. */
export const MIN_SEARCH = 2;

/**
 * The address of the results page for a text.
 *
 * @param q - The text to find.
 * @param environment - The environment to search; null leaves the choice to the page.
 * @returns The path with its query, each part encoded.
 */
export function searchPath(q: string, environment: string | null): string {
  const query = new URLSearchParams({ q });
  if (environment !== null) {
    query.set("env", environment);
  }
  return `/search?${query.toString()}`;
}
