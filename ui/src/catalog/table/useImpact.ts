/**
 * Reads what depends on a table or a column, a page at a time.
 *
 * @packageDocumentation
 */
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import type { GraphNodeOut, GraphOut } from "../../api";
import { getImpact } from "../../api/graph";
import { useResource } from "../../shell/useResource";
import { problemText } from "../../sign-in/messages";

/** What {@link useImpact} hands back. */
export interface ImpactRead {
  /** Every node of the pages read so far, the start first; undefined until the first page. */
  readonly nodes: readonly GraphNodeOut[] | undefined;
  /** Every edge of the pages read so far: an asset's `builds` edge may come on any page. */
  readonly edges: GraphOut["edges"];
  /** Whether the server has another page. */
  readonly more: boolean;
  /** Whether the next page is on its way. */
  readonly loadingMore: boolean;
  /** The cause and next step when the latest read failed, the first page or a later one; else null. */
  readonly error: string | null;
  /** Reads the next page and appends it. */
  readonly loadMore: () => void;
  /** Reads the first page again, and drops the later ones. */
  readonly reload: () => void;
}

/** The pages after the first, for the first page they follow. */
interface Later {
  /** The first page these follow; a new first page starts again without them. */
  readonly of: GraphOut | undefined;
  /** The pages, in order. */
  readonly pages: readonly GraphOut[];
  /** Whether the next one is on its way. */
  readonly loading: boolean;
  /** Why the latest of them could not be read, else null. */
  readonly error: string | null;
}

/** No later page. */
const NONE: Later = { of: undefined, pages: [], loading: false, error: null };

/**
 * Reads the first page of what depends on `start` now and whenever it changes, and each next
 * page on `loadMore`, appending its nodes and edges. A page that arrives for an older first page
 * is dropped.
 *
 * @param environment - The environment's name.
 * @param start - The start's node id, such as `table:<uuid>` or `column:<uuid>/store_id`.
 * @returns The nodes and edges read so far, and the ways to read on.
 */
export function useImpact(environment: string, start: string): ImpactRead {
  const { t } = useTranslation();
  const load = useCallback(() => getImpact(environment, start), [environment, start]);
  const first = useResource(load);
  const [later, setLater] = useState<Later>(NONE);
  const base = first.data;
  const mine = later.of === base ? later : NONE;
  const pages = useMemo(
    () => (base === undefined ? [] : [base, ...mine.pages]),
    [base, mine.pages],
  );
  const last = pages.at(-1);
  const cursor = last?.next_cursor ?? null;
  const loadMore = useCallback(() => {
    if (cursor === null) {
      return;
    }
    setLater((previous) => ({
      of: base,
      pages: previous.of === base ? previous.pages : [],
      loading: true,
      error: null,
    }));
    getImpact(environment, start, cursor).then(
      (page) => {
        setLater((previous) =>
          previous.of === base
            ? { of: base, pages: [...previous.pages, page], loading: false, error: null }
            : previous,
        );
      },
      (failure: unknown) => {
        setLater((previous) =>
          previous.of === base
            ? { ...previous, loading: false, error: problemText(t, failure) }
            : previous,
        );
      },
    );
  }, [base, cursor, environment, start, t]);
  const { reload: again } = first;
  const reload = useCallback(() => {
    setLater(NONE);
    again();
  }, [again]);
  const nodes = useMemo(
    () => (base === undefined ? undefined : pages.flatMap((page) => page.nodes)),
    [base, pages],
  );
  const edges = useMemo(() => pages.flatMap((page) => page.edges), [pages]);
  return {
    nodes,
    edges,
    more: cursor !== null,
    loadingMore: mine.loading,
    error: first.error ?? mine.error,
    loadMore,
    reload,
  };
}
