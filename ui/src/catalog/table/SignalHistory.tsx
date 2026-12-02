/**
 * A table's signal history on its Health tab: what each health signal recorded over the server's
 * window, newest first, a page at a time, read on its own so that its failure leaves the rest of
 * the tab in place.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../../api";
import { type HealthSignalPageOut, listSignalHistory } from "../../api/history";
import type { HealthSignalOut } from "../../api/table";
import { ListHead } from "../../shell/ListHead";
import { PendingButton } from "../../shell/PendingButton";
import { useResource } from "../../shell/useResource";
import { VisibleText } from "../../shell/VisibleText";
import { problemText } from "../../sign-in/messages";
import { StatusGlyph } from "../../status/StatusGlyph";
import { When } from "../cells";
import { ReadFailed } from "../ReadFailed";
import { bandWords, observedWords } from "./health";
import { SIGNAL_NAMES, SIGNAL_STATES, wordOr } from "./healthWords";
import { useTableData } from "./TableContext";
import "./tableStrings";

/** Where the strings of the history are. */
const WORDS = "table.healthTab.signalHistory";

/**
 * One observation: when it was recorded, the signal and what it watches, the value it observed
 * against its usual value, and its outcome as glyph and word. Values a mask or a filter hides
 * stay hidden. The row opens nothing; it takes the focus by script after Show more.
 *
 * @param props - The observation.
 * @param props.signal - The observation.
 * @returns The row.
 */
function HistoryRow({ signal }: { readonly signal: HealthSignalOut }): JSX.Element {
  const { t, i18n } = useTranslation();
  const hidden = t("table.healthTab.signals.hidden");
  const fired = signal.state === "fired";
  return (
    <tr data-signal={signal.id} tabIndex={-1}>
      <td className="one-line">
        <When iso={signal.observed_at} never="" />
      </td>
      <td className="one-line">
        {wordOr(SIGNAL_NAMES, signal.signal, (name) => t(`table.healthTab.signals.names.${name}`))}
      </td>
      <td>
        {signal.column === null ? (
          t("table.healthTab.signals.wholeTable")
        ) : (
          <VisibleText text={signal.column} breakable name />
        )}
      </td>
      <td>
        {signal.values_hidden ? (
          hidden
        ) : signal.observed === null ? (
          t("table.healthTab.signals.nothing")
        ) : (
          <VisibleText text={observedWords(signal.signal, signal.observed, t, i18n.language)} />
        )}
      </td>
      <td>
        {signal.values_hidden ? (
          hidden
        ) : signal.band === null ? (
          t("table.healthTab.signals.noBand")
        ) : (
          <VisibleText
            text={bandWords(signal.signal, signal.band, signal.observed, t, i18n.language)}
          />
        )}
      </td>
      <td>
        <span className="glyph-word">
          {fired && <StatusGlyph kind={signal.effect === "block" ? "failed" : "warning"} />}
          {signal.state === "ok" && <StatusGlyph kind="succeeded" />}
          {wordOr(SIGNAL_STATES, signal.state, (state) =>
            t(`table.healthTab.signals.states.${state}`),
          )}
        </span>
      </td>
    </tr>
  );
}

/**
 * The Signal history panel: every observation of the table's health signals over the server's
 * window, newest first, with Show more while the server has another page. Once a page arrives,
 * its first row takes the focus, or the panel's heading when it brought none and no more, or
 * failed. It says while the first page reads, and that no signal was recorded only when the
 * server has none at all. A refusal (403) says why and whom to ask, with no Try again; any other
 * failure says why with Try again, inside this panel only, which puts the focus on the panel's
 * heading while it reads again.
 *
 * @returns The panel.
 */
export function SignalHistory(): JSX.Element {
  const { t } = useTranslation();
  const { ref } = useTableData();
  const { environment, namespace, name } = ref;
  const load = useCallback(
    () => listSignalHistory({ environment, namespace, name }),
    [environment, namespace, name],
  );
  const first = useResource(load);
  // The pages after the first, which Show more appends; while one is on its way, Show more is
  // pending and takes no press.
  const [later, setLater] = useState<readonly HealthSignalPageOut[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);
  const [laterError, setLaterError] = useState<unknown>(null);
  // How many rows there were when Show more was pressed; null when no page is awaited.
  const focusFrom = useRef<number | null>(null);
  const holder = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const pages = first.data === undefined ? [] : [first.data, ...later];
  const shown = pages.flatMap((page) => page.items);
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
    const row = (holder.current as HTMLElement).querySelectorAll<HTMLElement>("tbody tr")[from];
    if (row !== undefined) {
      row.focus();
    } else if (cursor === null) {
      (heading.current as HTMLHeadingElement).focus();
    }
  });
  const more = (): void => {
    focusFrom.current = shown.length;
    setLoadingMore(true);
    setLaterError(null);
    listSignalHistory({ environment, namespace, name }, cursor).then(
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
  const refused = [first.failure, laterError].some(
    (error) => error instanceof ApiError && error.status === 403,
  );
  let body: JSX.Element;
  if (refused) {
    body = <p>{t(`${WORDS}.refused`)}</p>;
  } else if (first.data === undefined) {
    body =
      // Try again reads once more: it says so, rather than the failure, until the answer comes.
      first.busy || first.error === null ? (
        <p role="status">{t(`${WORDS}.reading`)}</p>
      ) : (
        <ReadFailed message={first.error} onRetry={retry} />
      );
  } else {
    body = (
      <div ref={holder}>
        {shown.length > 0 && (
          <div
            className="list-scroll signal-history-scroll"
            role="region"
            aria-label={t(`${WORDS}.region`)}
            // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            tabIndex={0}
          >
            <table className="list list-static health-list signal-history-list">
              <ListHead
                columns={[
                  t(`${WORDS}.recorded`),
                  t(`${WORDS}.signal`),
                  t(`${WORDS}.column`),
                  t(`${WORDS}.value`),
                  t(`${WORDS}.usual`),
                  t(`${WORDS}.outcome`),
                ]}
                hidden={[]}
              />
              <tbody>
                {shown.map((signal) => (
                  <HistoryRow key={signal.id} signal={signal} />
                ))}
              </tbody>
            </table>
          </div>
        )}
        {shown.length === 0 && cursor === null && <p className="second">{t(`${WORDS}.none`)}</p>}
        {laterError === null ? (
          cursor !== null && (
            <div className="button-row">
              <PendingButton className="button" pending={loadingMore} onPress={more}>
                {t(`${WORDS}.showMore`)}
              </PendingButton>
            </div>
          )
        ) : (
          <ReadFailed message={problemText(t, laterError)} onRetry={retryMore} />
        )}
      </div>
    );
  }
  return (
    <section className="health-section flat-panel">
      <h2 className="block-heading" tabIndex={-1} ref={heading}>
        {t(`${WORDS}.heading`)}
      </h2>
      {body}
    </section>
  );
}
