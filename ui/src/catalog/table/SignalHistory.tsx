/**
 * A table's signal history on its Health tab: what each health signal recorded over the server's
 * window, newest first, a page at a time, read on its own so that its failure leaves the rest of
 * the tab in place.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../../api";
import { listSignalHistory } from "../../api/history";
import type { HealthSignalOut } from "../../api/table";
import { ListHead } from "../../shell/ListHead";
import { PendingButton } from "../../shell/PendingButton";
import { useResource } from "../../shell/useResource";
import { problemText } from "../../sign-in/messages";
import { When } from "../cells";
import { ReadFailed } from "../ReadFailed";
import { SignalState, SignalValueCells, SignalWhatCells } from "./signalCells";
import { useTableData } from "./TableContext";
import { useLaterPages } from "../../shell/useLaterPages";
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
  return (
    <tr data-signal={signal.id} tabIndex={-1}>
      <td className="one-line">
        <When iso={signal.observed_at} never="" />
      </td>
      <SignalWhatCells signal={signal} />
      <SignalValueCells signal={signal} />
      <td>
        <SignalState signal={signal} />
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
  const readPage = useCallback(
    (cursor: string | null) => listSignalHistory({ environment, namespace, name }, cursor),
    [environment, namespace, name],
  );
  const { pages, cursor, loadingMore, laterError, holder, heading, more, retry, retryMore } =
    useLaterPages(first, readPage, "tbody tr");
  const shown = pages.flatMap((page) => page.items);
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
