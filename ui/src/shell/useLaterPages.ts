/**
 * The pages after the first of a list read page by page, and where the focus goes as they come:
 * shared by a table's Signal history, a check's history and a task's history.
 *
 * @packageDocumentation
 */
import { type RefObject, useEffect, useRef, useState } from "react";

import type { Resource } from "./useResource";

/** A page of a list: its items and the cursor of the next page, null after the last. */
interface Page {
  /** The page's items. */
  readonly items: readonly unknown[];
  /** The next page's cursor; null after the last. */
  readonly next_cursor: string | null;
}

/** What {@link useLaterPages} hands back. */
export interface LaterPages<P extends Page> {
  /** Every page read so far, the first first; none until the first arrives. */
  readonly pages: readonly P[];
  /** The next page's cursor; null when there is none. */
  readonly cursor: string | null;
  /** Whether the next page is on its way: Show more is pending meanwhile. */
  readonly loadingMore: boolean;
  /** Why the latest later page could not be read; else null. */
  readonly laterError: unknown;
  /** The element that holds the rows. */
  readonly holder: RefObject<HTMLDivElement | null>;
  /** The heading above the list, which needs `tabIndex={-1}`. */
  readonly heading: RefObject<HTMLHeadingElement | null>;
  /** Reads the next page and appends it: Show more. */
  readonly more: () => void;
  /** Reads the first page again, the focus on the heading meanwhile: its Try again. */
  readonly retry: () => void;
  /** Reads the failed later page again, the focus on the heading meanwhile: its Try again. */
  readonly retryMore: () => void;
}

/**
 * Appends the next page on `more`. Once a page arrives, the first new row (the `target`
 * elements under `holder`, one per item) takes the focus; with none, and no more to read, the
 * heading takes it, as it does when the page failed, since Show more went with it. Each Try
 * again puts the focus on the heading while it reads.
 *
 * @param first - The first page's read.
 * @param readPage - Reads the page at a cursor.
 * @param target - The selector, under `holder`, of the element of each row that takes the focus.
 * @param given - The heading above the list when the list's owner renders it (a panel's eager
 *   heading around a lazy list); the hook's own otherwise.
 * @returns The pages and the ways to read on.
 */
export function useLaterPages<P extends Page>(
  first: Resource<P>,
  readPage: (cursor: string | null) => Promise<P>,
  target: string,
  given?: RefObject<HTMLHeadingElement | null>,
): LaterPages<P> {
  const [later, setLater] = useState<readonly P[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);
  const [laterError, setLaterError] = useState<unknown>(null);
  // How many rows there were when Show more was pressed; null when no page is awaited.
  const focusFrom = useRef<number | null>(null);
  const holder = useRef<HTMLDivElement>(null);
  const own = useRef<HTMLHeadingElement>(null);
  const heading = given ?? own;
  const pages = first.data === undefined ? [] : [first.data, ...later];
  const count = pages.reduce((sum, page) => sum + page.items.length, 0);
  const cursor = pages.at(-1)?.next_cursor ?? null;
  // No dependency list on purpose: it runs after every render, and `focusFrom` says when to act.
  useEffect(() => {
    const from = focusFrom.current;
    if (from === null || loadingMore) {
      return;
    }
    focusFrom.current = null;
    // A failed page took Show more away: the heading takes the focus, above what says why.
    if (laterError !== null) {
      (heading.current as HTMLHeadingElement).focus();
      return;
    }
    // The page is in: its first row takes the focus; with none, and Show more gone, the heading.
    const row = (holder.current as HTMLElement).querySelectorAll<HTMLElement>(target)[from];
    if (row !== undefined) {
      row.focus();
    } else if (cursor === null) {
      (heading.current as HTMLHeadingElement).focus();
    }
  });
  const more = (): void => {
    focusFrom.current = count;
    setLoadingMore(true);
    setLaterError(null);
    readPage(cursor).then(
      (page) => {
        setLoadingMore(false);
        setLater((previous) => [...previous, page]);
      },
      (error: unknown) => {
        setLoadingMore(false);
        setLaterError(error);
      },
    );
  };
  // Try again gives way to the reading line or to Show more: the heading keeps the focus meanwhile.
  const retry = (): void => {
    (heading.current as HTMLHeadingElement).focus();
    first.reload();
  };
  const retryMore = (): void => {
    (heading.current as HTMLHeadingElement).focus();
    more();
  };
  return { pages, cursor, loadingMore, laterError, holder, heading, more, retry, retryMore };
}
