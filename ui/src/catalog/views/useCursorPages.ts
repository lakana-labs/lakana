/**
 * Reads a list a page at a time by cursor, for the Catalog's views.
 *
 * @packageDocumentation
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../../api/client";
import type { CursorPage } from "../../api/manage";
import { problemText } from "../../sign-in/messages";
import { useTextLanguageSaves } from "../../shell/textLanguage";
import { readPagesAgain } from "../readPagesAgain";

/** What {@link useCursorPages} hands back. */
export interface CursorPages<T> {
  /** The rows read so far; undefined until the first page of the current key arrives. */
  readonly items: readonly T[] | undefined;
  /** The cause and next step when the latest read failed, else null. */
  readonly error: string | null;
  /**
   * The HTTP status the server answered the latest failed read with; undefined when none
   * failed, or the server could not be reached (status 0 of a network failure is not an answer).
   */
  readonly status?: number | undefined;
  /** Whether a page is on its way, the first or a later one. */
  readonly busy: boolean;
  /** Whether another page can be read. */
  readonly hasMore: boolean;
  /** Reads the next page and appends it. */
  readonly loadMore: () => Promise<void>;
  /** Reads the list again from its first page. */
  readonly reload: () => void;
  /**
   * Whether the read in a newly saved language of table and column texts failed: the rows stay,
   * some of their texts in the language before. Left out by lists that never follow it.
   */
  readonly textsStale?: boolean;
}

/** Options of {@link useCursorPages}. */
export interface CursorPagesOptions {
  /**
   * Whether the list shows catalog texts (the Glossary, the Catalog's views), so a saved language
   * of table and column texts reads it again. Off by default: an audited list (the audit log, the
   * raw files) is never read again for it.
   */
  readonly followsTextLanguage?: boolean;
}

interface State<T> {
  readonly key: string;
  readonly items: readonly T[] | undefined;
  readonly next: string | null;
  readonly error: string | null;
  readonly status: number | undefined;
  readonly loading: "first" | "more" | null;
  /** How many pages are shown. */
  readonly pages: number;
  /** Whether the read in a newly saved text language failed. */
  readonly textsStale: boolean;
}

/**
 * The status the server answered a failed read with.
 *
 * @param failure - What the read threw.
 * @returns The status; undefined when the server did not answer (a network failure, or a
 *   failure that is not an `ApiError`).
 */
function answeredWith(failure: unknown): number | undefined {
  return failure instanceof ApiError && failure.status > 0 ? failure.status : undefined;
}

/**
 * The rows of a later page that are not shown yet.
 *
 * @template T - A row.
 * @param shown - The rows shown.
 * @param page - The rows of the page read.
 * @param idOf - A row's identity; without it, every row of the page.
 * @returns The rows to append.
 */
function newRows<T>(
  shown: readonly T[],
  page: readonly T[],
  idOf: ((item: T) => string) | undefined,
): readonly T[] {
  if (idOf === undefined) {
    return page;
  }
  const seen = new Set(shown.map(idOf));
  return page.filter((item) => !seen.has(idOf(item)));
}

/**
 * Reads the first page whenever `key` changes and the next pages on `loadMore`. A new key
 * starts again and shows none of the old rows; an answer for an older key or round is dropped.
 *
 * @template T - A row.
 * @param key - What the list is of (an environment and a namespace); a new one starts again.
 * @param load - Reads a page from a cursor; null for the first.
 * @param order - The order the list is read in; a new one reads the first page again, and the
 *   rows shown stay, marked busy, until it arrives, so the header that sorted keeps the focus.
 * @param idOf - A row's identity. With it, a row a later page repeats is shown once: in an
 *   order by a value that changes (a state, a time of change), a row can move from one page to
 *   the next while the list is paged.
 * @param options - Whether a saved language of table and column texts reads the list again.
 * @returns The rows, the state of the read and the two ways to read on.
 */
export function useCursorPages<T>(
  key: string,
  load: (cursor: string | null) => Promise<CursorPage<T>>,
  order = "",
  idOf?: (item: T) => string,
  options: CursorPagesOptions = {},
): CursorPages<T> {
  const { t } = useTranslation();
  const [state, setState] = useState<State<T>>({
    key,
    items: undefined,
    next: null,
    error: null,
    status: undefined,
    loading: "first",
    pages: 0,
    textsStale: false,
  });
  const [round, setRound] = useState(0);
  // A saved language of table and column texts reads every shown page again, where asked.
  const saves = useTextLanguageSaves();
  const language = options.followsTextLanguage === true ? saves : 0;
  const generation = useRef(0);
  const reader = useRef(load);
  const identity = useRef(idOf);
  const shown = useRef(state);
  // The words of a failure are made when it happens: a change of the interface language must
  // not read the list again.
  const words = useRef(t);
  useEffect(() => {
    reader.current = load;
    words.current = t;
    identity.current = idOf;
    shown.current = state;
  });

  useEffect(() => {
    generation.current += 1;
    const mine = generation.current;
    setState((previous) => ({
      key,
      items: previous.key === key ? previous.items : undefined,
      next: null,
      error: null,
      status: undefined,
      loading: "first",
      pages: previous.key === key ? previous.pages : 0,
      textsStale: false,
    }));
    reader.current(null).then(
      (first) => {
        if (mine === generation.current) {
          setState({
            key,
            items: first.items,
            next: first.nextCursor,
            error: null,
            status: undefined,
            loading: null,
            pages: 1,
            textsStale: false,
          });
        }
      },
      (failure: unknown) => {
        if (mine === generation.current) {
          setState({
            key,
            items: undefined,
            next: null,
            error: problemText(words.current, failure),
            status: answeredWith(failure),
            loading: null,
            pages: 0,
            textsStale: false,
          });
        }
      },
    );
  }, [key, order, round]);

  // A newly saved text language reads every page shown again and swaps the rows in at once, so
  // the list keeps its length and the scroll; a failure keeps the rows and says so quietly.
  const heard = useRef(language);
  useEffect(() => {
    if (heard.current === language) {
      return;
    }
    heard.current = language;
    const before = shown.current;
    if (before.items === undefined) {
      setRound((previous) => previous + 1);
      return;
    }
    generation.current += 1;
    const mine = generation.current;
    readPagesAgain(reader.current, (page) => page.nextCursor, before.pages).then(
      (read) => {
        if (mine === generation.current) {
          const rows = read.reduce<readonly T[]>(
            (shownRows, page) => [
              ...shownRows,
              ...newRows(shownRows, page.items, identity.current),
            ],
            [],
          );
          setState((previous) => ({
            ...previous,
            items: rows,
            next: read.at(-1)?.nextCursor ?? null,
            error: null,
            status: undefined,
            loading: null,
            pages: read.length,
            textsStale: false,
          }));
        }
      },
      () => {
        if (mine === generation.current) {
          setState((previous) => ({ ...previous, loading: null, textsStale: true }));
        }
      },
    );
  }, [language]);

  const current = state.key === key;
  const { next, items } = state;
  const loadMore = useCallback(async () => {
    if (!current || next === null || items === undefined) {
      return;
    }
    const mine = generation.current;
    setState((previous) => ({ ...previous, error: null, status: undefined, loading: "more" }));
    try {
      const more = await reader.current(next);
      if (mine === generation.current) {
        setState((previous) => ({
          key,
          items: [...items, ...newRows(items, more.items, idOf)],
          next: more.nextCursor,
          error: null,
          status: undefined,
          loading: null,
          pages: previous.pages + 1,
          textsStale: previous.textsStale,
        }));
      }
    } catch (failure: unknown) {
      if (mine === generation.current) {
        setState((previous) => ({
          ...previous,
          error: problemText(words.current, failure),
          status: answeredWith(failure),
          loading: null,
        }));
      }
    }
  }, [current, key, next, items, idOf]);

  const reload = useCallback(() => {
    setRound((previous) => previous + 1);
  }, []);

  return {
    items: current ? items : undefined,
    error: current ? state.error : null,
    status: current ? state.status : undefined,
    busy: !current || state.loading !== null,
    hasMore: current && state.next !== null && state.loading !== "first",
    loadMore,
    reload,
    textsStale: current && state.textsStale,
  };
}
