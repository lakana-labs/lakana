/**
 * Reads the catalog list a page at a time for a view.
 *
 * @packageDocumentation
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { listTables } from "../api";
import type { TableListItemOut } from "../api";
import { useTextLanguageSaves } from "../shell/textLanguage";
import { problemText } from "../sign-in/messages";
import { readPagesAgain } from "./readPagesAgain";
import { type CatalogView, viewQuery } from "./view";

/** What {@link useTablePages} hands back. */
export interface TablePages {
  /** The rows read so far; undefined until the first page of the first view arrives. */
  readonly items: readonly TableListItemOut[] | undefined;
  /** Whether a page is on its way, the first of a view or a later one. */
  readonly busy: boolean;
  /** The cause and next step when the latest read failed, else null. */
  readonly error: string | null;
  /** Whether the server stopped looking before it had seen every table. */
  readonly capped: boolean;
  /** Whether another page can be read; false while a new view's first page is on its way. */
  readonly hasMore: boolean;
  /** Reads the next page and appends it. */
  readonly loadMore: () => Promise<void>;
  /** Reads the view again from its first page. */
  readonly reload: () => void;
  /**
   * Whether the read in a newly saved language of table and column texts failed: the rows stay,
   * some of their texts in the language before.
   */
  readonly textsStale: boolean;
}

interface State {
  readonly items: readonly TableListItemOut[] | undefined;
  readonly next: string | null;
  readonly capped: boolean;
  readonly error: string | null;
  readonly loading: "first" | "more" | null;
  /** How many pages are shown. */
  readonly pages: number;
  /** Whether the read in a newly saved text language failed. */
  readonly textsStale: boolean;
}

/**
 * The key of a row, which no two rows of a list share.
 *
 * @param row - The row.
 * @returns The key.
 */
function keyOf(row: TableListItemOut): string {
  return JSON.stringify([row.environment, row.namespace, row.name]);
}

/**
 * Reads the first page of a view whenever the view changes and the next pages on `loadMore`. The
 * rows of the previous view stay while the new one loads; an answer for an older view or an
 * older round is dropped, so a slow answer never replaces a newer one; a cursor is never sent
 * to another view.
 *
 * @param view - The view to read.
 * @returns The rows, the state of the read and the two ways to read on.
 */
export function useTablePages(view: CatalogView): TablePages {
  const { t } = useTranslation();
  const [state, setState] = useState<State>({
    items: undefined,
    next: null,
    capped: false,
    error: null,
    loading: view.view === "all" ? "first" : null,
    pages: 0,
    textsStale: false,
  });
  const [round, setRound] = useState(0);
  // The list shows catalog texts: a saved language of them reads every shown page again.
  const language = useTextLanguageSaves();
  const generation = useRef(0);
  const { environment, namespace, view: kind, q, sort, order } = view;
  const shown = useRef(state);
  const query = useRef(view);
  useEffect(() => {
    shown.current = state;
    query.current = view;
  });

  useEffect(() => {
    generation.current += 1;
    const mine = generation.current;
    if (kind !== "all") {
      // Another view lists something else; no table list is read for it.
      setState({
        items: undefined,
        next: null,
        capped: false,
        error: null,
        loading: null,
        pages: 0,
        textsStale: false,
      });
      return;
    }
    setState((previous) => ({ ...previous, error: null, loading: "first", textsStale: false }));
    listTables(viewQuery({ environment, namespace, view: kind, q, sort, order }, null)).then(
      (page) => {
        if (mine === generation.current) {
          setState({
            items: page.items,
            next: page.next_cursor,
            capped: page.capped,
            error: null,
            loading: null,
            pages: 1,
            textsStale: false,
          });
        }
      },
      (failure: unknown) => {
        if (mine === generation.current) {
          setState({
            items: undefined,
            next: null,
            capped: false,
            error: problemText(t, failure),
            loading: null,
            pages: 0,
            textsStale: false,
          });
        }
      },
    );
  }, [environment, namespace, kind, q, sort, order, round, t]);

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
    const read = (cursor: string | null): ReturnType<typeof listTables> =>
      listTables(viewQuery(query.current, cursor));
    readPagesAgain(read, (page) => page.next_cursor, before.pages).then(
      (pages) => {
        if (mine === generation.current) {
          const rows: TableListItemOut[] = [];
          const seen = new Set<string>();
          for (const row of pages.flatMap((page) => page.items)) {
            if (!seen.has(keyOf(row))) {
              seen.add(keyOf(row));
              rows.push(row);
            }
          }
          const last = pages.at(-1);
          setState({
            items: rows,
            next: last?.next_cursor ?? null,
            capped: last?.capped ?? false,
            error: null,
            loading: null,
            pages: pages.length,
            textsStale: false,
          });
        }
      },
      () => {
        if (mine === generation.current) {
          setState((previous) => ({ ...previous, loading: null, textsStale: true }));
        }
      },
    );
  }, [language]);

  const { next, items } = state;
  const loadMore = useCallback(async () => {
    if (next === null || items === undefined) {
      return;
    }
    const mine = generation.current;
    setState((previous) => ({ ...previous, error: null, loading: "more" }));
    try {
      const page = await listTables(
        viewQuery({ environment, namespace, view: kind, q, sort, order }, next),
      );
      if (mine === generation.current) {
        const seen = new Set(items.map(keyOf));
        setState((previous) => ({
          items: [...items, ...page.items.filter((row) => !seen.has(keyOf(row)))],
          next: page.next_cursor,
          capped: page.capped,
          error: null,
          loading: null,
          pages: previous.pages + 1,
          textsStale: previous.textsStale,
        }));
      }
    } catch (failure: unknown) {
      if (mine === generation.current) {
        setState((previous) => ({ ...previous, error: problemText(t, failure), loading: null }));
      }
    }
  }, [environment, namespace, kind, q, sort, order, next, items, t]);

  const reload = useCallback(() => {
    setRound((previous) => previous + 1);
  }, []);

  return {
    items: state.items,
    busy: state.loading !== null,
    error: state.error,
    capped: state.capped,
    hasMore: state.next !== null && state.loading !== "first",
    loadMore,
    reload,
    textsStale: state.textsStale,
  };
}
