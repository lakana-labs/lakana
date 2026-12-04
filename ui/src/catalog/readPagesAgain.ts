/**
 * Reads a paged list again as far as it is shown, for a list whose texts follow a newly saved
 * language of table and column texts.
 *
 * @packageDocumentation
 */

/**
 * Reads the first `count` pages again, each from the cursor the page before it answered, and
 * stops early at a page without a next cursor.
 *
 * @template P - A page.
 * @param read - Reads the page at a cursor; null for the first.
 * @param cursorOf - The cursor of the page after a page; null for the last.
 * @param count - How many pages are shown.
 * @returns The pages read, in order.
 */
export async function readPagesAgain<P>(
  read: (cursor: string | null) => Promise<P>,
  cursorOf: (page: P) => string | null,
  count: number,
): Promise<P[]> {
  const pages: P[] = [];
  let cursor: string | null = null;
  do {
    const page = await read(cursor);
    pages.push(page);
    cursor = cursorOf(page);
  } while (cursor !== null && pages.length < count);
  return pages;
}
