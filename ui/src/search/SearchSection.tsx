/**
 * One kind's hits on the results page: the first five, and Show all N for the rest, read in place
 * a page at a time.
 *
 * @packageDocumentation
 */
import { type JSX, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { type SearchKindOut, searchKindPage } from "../api/search";
import { openFromCell } from "../catalog/cells";
import { ReadFailed } from "../catalog/ReadFailed";
import { ListHead } from "../shell/ListHead";
import { PendingButton } from "../shell/PendingButton";
import { useLaterPages } from "../shell/useLaterPages";
import type { Resource } from "../shell/useResource";
import { problemText } from "../sign-in/messages";
import { HitText } from "./HitText";
import { hitPath } from "./hitPath";
import "./searchStrings";
import { wordFor } from "../i18n/serverWord";

/** One page of a kind's hits, as {@link useLaterPages} reads it. */
interface HitPage {
  /** The hits. */
  readonly items: SearchKindOut["results"];
  /** Where the next page starts; null after the last. */
  readonly next_cursor: string | null;
}

/** The cursor of the page after the first hits: the search route is not asked yet, so it has none. */
const NOT_READ = "not-read";

/** Properties of {@link SearchSection}. */
export interface SearchSectionProps {
  /** The environment searched. */
  readonly environment: string;
  /** The text searched. */
  readonly q: string;
  /** One kind's answer: its count and its first hits. */
  readonly group: SearchKindOut;
  /** Reads the search again: what reading the first rows again means. */
  readonly reload: () => void;
}

/**
 * Renders a section: its heading ("Tables · 12", "Tables · 100+" when the count is a floor), the
 * first hits as rows that open their object, and, when more can be read, **Show all N** (**Show
 * all N+** when capped), which reads the next hits in place and moves the focus to the first new
 * row. **Show more** reads another page while the server has one; **Show fewer** hides the later
 * rows again, kept. A later page that fails leaves the rows and says why, with Try again.
 *
 * @param props - The environment, the text and the kind's answer.
 * @param props.environment - The environment searched.
 * @param props.q - The text searched.
 * @param props.group - The kind's answer.
 * @param props.reload - Reads the search again.
 * @returns The section.
 */
export function SearchSection({ environment, q, group, reload }: SearchSectionProps): JSX.Element {
  const { t } = useTranslation();
  const headingId = useId();
  const tableId = useId();
  const [now] = useState(() => Date.now());
  const [expanded, setExpanded] = useState(false);
  const reopened = useRef(false);
  const shown = group.results.length;
  const first: Resource<HitPage> = {
    data: {
      items: group.results,
      next_cursor: group.count > shown || group.capped ? NOT_READ : null,
    },
    error: null,
    failure: null,
    busy: false,
    reload,
  };
  const { pages, cursor, loadingMore, laterError, holder, heading, more, retryMore } =
    useLaterPages(
      first,
      async (from) => {
        if (from !== NOT_READ) {
          const page = await searchKindPage(environment, q, group.kind, from);
          return { items: page.items, next_cursor: page.nextCursor };
        }
        // Its own list starts with the hits already shown, in the same order: read a page beyond them.
        const page = await searchKindPage(environment, q, group.kind, null, shown);
        return { items: page.items.slice(shown), next_cursor: page.nextCursor };
      },
      "tbody tr",
    );
  const hits = pages.flatMap((page) => page.items);
  // Show all after Show fewer, with later pages already read: no read, the focus moves here.
  useEffect(() => {
    if (!reopened.current) {
      return;
    }
    reopened.current = false;
    holder.current?.querySelectorAll<HTMLElement>("tbody tr")[shown]?.focus();
  }, [expanded, holder, shown]);
  const rows = expanded ? hits : hits.slice(0, shown);
  const hasMore = group.count > shown || group.capped;
  const title = t(group.capped ? "search.headingMore" : "search.heading", {
    kind: wordFor(t, `search.kinds.${group.kind}`, group.kind),
    count: group.count,
  });
  return (
    <section className="flat-panel search-section" aria-labelledby={headingId}>
      <div className="panel-head">
        <h2 className="panel-title" id={headingId} tabIndex={-1} ref={heading}>
          {title}
        </h2>
      </div>
      <div ref={holder}>
        <table className="list" id={tableId}>
          <ListHead columns={[t("search.columns.hit")]} hidden={[t("list.open")]} />
          <tbody>
            {rows.map((hit, index) => {
              const to = hitPath(environment, hit);
              return (
                <tr
                  // The server gives a hit no identity; its place in the list is the key.
                  key={index}
                  tabIndex={-1}
                  {...(to === null ? {} : { onClick: openFromCell })}
                >
                  <td>
                    <HitText environment={environment} hit={hit} now={now} to={to} />
                  </td>
                  <td>
                    <span className="chevron" aria-hidden="true">
                      ›
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {expanded && laterError !== null && (
        <ReadFailed message={problemText(t, laterError)} onRetry={retryMore} />
      )}
      {hasMore && (
        <p className="panel-foot">
          <button
            type="button"
            className="link-button"
            aria-expanded={expanded}
            aria-controls={tableId}
            onClick={() => {
              if (expanded) {
                setExpanded(false);
              } else {
                setExpanded(true);
                // A page already on its way is read once, and takes the focus when it arrives.
                if (!loadingMore) {
                  if (pages.length === 1) {
                    more();
                  } else {
                    reopened.current = true;
                  }
                }
              }
            }}
          >
            {expanded
              ? t("search.showFewer")
              : t(group.capped ? "search.showAllMore" : "search.showAll", { count: group.count })}
          </button>
          {expanded && cursor !== null && pages.length > 1 && laterError === null && (
            <PendingButton className="button" pending={loadingMore} onPress={more}>
              {t("search.showMore")}
            </PendingButton>
          )}
        </p>
      )}
    </section>
  );
}
