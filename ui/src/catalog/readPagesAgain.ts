/**
 * Reads a paged list again as far as it is shown, for a list whose texts follow a newly saved
 * language of table and column texts.
 *
 * @packageDocumentation
 */
import { type RefObject, useEffect, useRef } from "react";

/**
 * Reads the first `count` pages again, each from the cursor the page before it answered, and
 * stops early at a page without a next cursor.
 *
 * @template P - A page.
 * @param read - Reads the page at a cursor; null for the first.
 * @param cursorOf - The cursor of the page after a page; null for the last.
 * @param count - How many pages are shown.
 * @returns The pages read, in order, and the last of them.
 */
export async function readPagesAgain<P>(
  read: (cursor: string | null) => Promise<P>,
  cursorOf: (page: P) => string | null,
  count: number,
): Promise<{ readonly pages: P[]; readonly last: P }> {
  let last = await read(null);
  const pages = [last];
  let cursor = cursorOf(last);
  while (cursor !== null && pages.length < count) {
    last = await read(cursor);
    pages.push(last);
    cursor = cursorOf(last);
  }
  return { pages, last };
}

/** What {@link usePagesAgain} needs of a paged list. */
export interface PagesAgain<P> {
  /** The count of saved text languages; a change reads the list again. */
  readonly language: number;
  /** The list's read counter: a newer read drops the answer of this one. */
  readonly generation: RefObject<number>;
  /** How many pages are shown; null while no rows are. */
  readonly shownPages: () => number | null;
  /** Reads the page at a cursor. */
  readonly read: (cursor: string | null) => Promise<P>;
  /** The cursor of the page after a page. */
  readonly cursorOf: (page: P) => string | null;
  /** Shows the pages read again, all at once; `last` is the last of them. */
  readonly onRead: (pages: P[], last: P) => void;
  /** Keeps the rows and says that their texts could not be read again. */
  readonly onFailed: () => void;
  /** Reads the list from its start, when no rows are shown yet. */
  readonly onNothingShown: () => void;
}

/**
 * Once a new text language is saved, reads every page a list shows again and hands them over at
 * once, so the list keeps its length and the scroll; a failure keeps the rows (`onFailed`).
 *
 * @template P - A page.
 * @param list - The list and what to do with the answer.
 */
export function usePagesAgain<P>(list: PagesAgain<P>): void {
  const latest = useRef(list);
  useEffect(() => {
    latest.current = list;
  });
  const { language } = list;
  const heard = useRef(language);
  useEffect(() => {
    if (heard.current === language) {
      return;
    }
    heard.current = language;
    const now = latest.current;
    const count = now.shownPages();
    if (count === null) {
      now.onNothingShown();
      return;
    }
    now.generation.current += 1;
    const mine = now.generation.current;
    const current = (): boolean => mine === now.generation.current;
    readPagesAgain(now.read, now.cursorOf, count).then(
      ({ pages, last }) => {
        if (current()) {
          latest.current.onRead(pages, last);
        }
      },
      () => {
        if (current()) {
          latest.current.onFailed();
        }
      },
    );
  }, [language]);
}
