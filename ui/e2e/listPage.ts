/**
 * The shape of every list the API answers, for the walks that answer a list route themselves.
 *
 * @packageDocumentation
 */

/** One page of a list. */
interface ListPage<T> {
  /** The entries of the page. */
  readonly items: readonly T[];
  /** The cursor of the next page; null on the last. */
  readonly next_cursor: string | null;
}

/**
 * Wraps the entries of a list as the server answers them.
 *
 * @template T - One entry.
 * @param items - The entries of the page.
 * @param next - The cursor of the next page; null on the last.
 * @returns The body.
 */
export function listPage<T>(items: readonly T[], next: string | null = null): ListPage<T> {
  return { items, next_cursor: next };
}
