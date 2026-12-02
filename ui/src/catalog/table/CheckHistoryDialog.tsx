/**
 * A check's history: every result of one check of the table, newest first, a page at a time, in
 * a dialog the Health tab opens from the address. It loads with its own chunk, so the history
 * stays out of the Health tab's.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback, useEffect, useRef, useState } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { ApiError, type TableRef } from "../../api";
import { type CheckResultOut, type CheckResultPageOut, listCheckResults } from "../../api/history";
import { jobRunPath } from "../../jobs/paths";
import { DialogClose } from "../../shell/DialogClose";
import { ListHead } from "../../shell/ListHead";
import { PendingButton } from "../../shell/PendingButton";
import { markedName, VisibleText } from "../../shell/VisibleText";
import { problemText } from "../../sign-in/messages";
import { StatusGlyph } from "../../status/StatusGlyph";
import { useResource } from "../../shell/useResource";
import { When } from "../cells";
import { ReadFailed } from "../ReadFailed";
import { OUTCOME_GLYPHS, wordOr } from "./healthWords";
import "./tableStrings";

/** Properties of {@link CheckHistoryDialog}. */
export interface CheckHistoryDialogProps {
  /**
   * The table whose Health tab opened it. A prop, not the page's context, so that the dialog's
   * chunk does not import the table page's.
   */
  readonly table: TableRef;
  /** The check's name, `<namespace>.<table>/<check>`. */
  readonly name: string;
  /** Closes the dialog: Close, ×, Escape and a press outside it all call it. */
  readonly onClose: () => void;
}

/** Properties of {@link ResultRow}. */
interface ResultRowProps {
  /** The result. */
  readonly result: CheckResultOut;
  /** The environment the run's page is in. */
  readonly environment: string;
}

/**
 * One result: when it finished, how it ended (with why it could not run), its failing rows and
 * its run, which the row opens.
 *
 * @param props - The result and the environment.
 * @param props.result - The result.
 * @param props.environment - The environment the run's page is in.
 * @returns The row.
 */
function ResultRow({ result, environment }: ResultRowProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const glyph = OUTCOME_GLYPHS[result.outcome];
  return (
    <tr>
      <td className="one-line">
        <When iso={result.finished_at} never="" />
      </td>
      <td>
        <span className="glyph-word">
          {glyph !== undefined && <StatusGlyph kind={glyph} />}
          {wordOr(Object.keys(OUTCOME_GLYPHS), result.outcome, (outcome) =>
            t(`table.healthTab.checks.outcome.${outcome}`),
          )}
        </span>
        {result.error !== null && (
          <span className="second">
            <VisibleText text={result.error} />
          </span>
        )}
      </td>
      <td className="number">
        {result.failing_rows === null
          ? t("table.healthTab.checks.notCounted")
          : new Intl.NumberFormat(i18n.language).format(result.failing_rows)}
      </td>
      <td>
        <Link className="row-name" to={jobRunPath(environment, result.run_id)}>
          {t("table.healthTab.checkHistory.runName", { id: result.run_id.slice(0, 8) })}
        </Link>
      </td>
      <td>
        <span className="chevron" aria-hidden="true">
          ›
        </span>
      </td>
    </tr>
  );
}

/**
 * The dialog: its title names the check; under it the check's results, newest first, each row
 * opening its run, and Show more while the server has another page, which moves the focus to the
 * first new row, or to the title when the page brought none and no more, or failed. It says while the first page reads, when the check has no result, and how many
 * results were left out because they check a table the reader may not read. A reader who may not
 * read the environment (403) is told why and whom to ask, with no Try again; any other failure
 * says why with Try again, which reads the page that failed once more, the focus on the title
 * meanwhile.
 *
 * @param props - The table, the check and the close handler.
 * @param props.table - The table whose Health tab opened it.
 * @param props.name - The check's name.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export default function CheckHistoryDialog({
  table: ref,
  name,
  onClose,
}: CheckHistoryDialogProps): JSX.Element {
  const { t } = useTranslation();
  const { environment } = ref;
  const table = `${ref.namespace}.${ref.name}`;
  const load = useCallback(
    () => listCheckResults(environment, table, name),
    [environment, table, name],
  );
  const first = useResource(load);
  // The pages after the first, which Show more appends; while one is on its way, Show more is
  // pending and takes no press.
  const [later, setLater] = useState<readonly CheckResultPageOut[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);
  const [laterError, setLaterError] = useState<unknown>(null);
  // How many rows there were when Show more was pressed; null when no page is awaited.
  const focusFrom = useRef<number | null>(null);
  const holder = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const pages = first.data === undefined ? [] : [first.data, ...later];
  const results = pages.flatMap((page) => page.items);
  const hidden = pages.reduce((sum, page) => sum + page.hidden, 0);
  const cursor = pages.at(-1)?.next_cursor ?? null;
  // No dependency list on purpose: it runs after every render, and `focusFrom` says when to act.
  useEffect(() => {
    const from = focusFrom.current;
    if (from === null || loadingMore) {
      return;
    }
    focusFrom.current = null;
    // A failed page took Show more away: the title takes the focus, above what says why.
    if (laterError !== null) {
      (heading.current as HTMLHeadingElement).focus();
      return;
    }
    // The page is in: its first row's link takes the focus; with none, and Show more gone, the title.
    const link = (holder.current as HTMLElement).querySelectorAll<HTMLElement>("tbody a")[from];
    if (link !== undefined) {
      link.focus();
    } else if (cursor === null) {
      (heading.current as HTMLHeadingElement).focus();
    }
  });
  const more = (): void => {
    focusFrom.current = results.length;
    setLoadingMore(true);
    setLaterError(null);
    listCheckResults(environment, table, name, cursor).then(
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
  // Try again gives way to the reading line or to Show more: the title keeps the focus meanwhile.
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
    body = (
      <p>{t("table.healthTab.checkHistory.refused", { environment: markedName(environment) })}</p>
    );
  } else if (first.data === undefined) {
    body =
      // Try again reads once more: it says so, rather than the failure, until the answer comes.
      first.busy || first.error === null ? (
        <p role="status">{t("table.healthTab.checkHistory.reading")}</p>
      ) : (
        <ReadFailed message={first.error} onRetry={retry} />
      );
  } else {
    body = (
      <div ref={holder}>
        {results.length === 0 ? (
          <p>{t("table.healthTab.checkHistory.none")}</p>
        ) : (
          <div
            className="list-scroll"
            role="region"
            aria-label={t("table.healthTab.checkHistory.region")}
            // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            tabIndex={0}
          >
            <table className="list check-history-list">
              <ListHead
                columns={[
                  t("table.healthTab.checkHistory.finished"),
                  t("table.healthTab.checkHistory.result"),
                  t("table.healthTab.checkHistory.failingRows"),
                  t("table.healthTab.checkHistory.run"),
                ]}
                hidden={[t("list.open")]}
              />
              <tbody>
                {results.map((result) => (
                  <ResultRow
                    key={`${result.run_id} ${result.finished_at}`}
                    result={result}
                    environment={environment}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
        {hidden > 0 && (
          <p className="second">{t("table.healthTab.checkHistory.hidden", { count: hidden })}</p>
        )}
        {laterError === null ? (
          cursor !== null && (
            <div className="button-row">
              <PendingButton className="button" pending={loadingMore} onPress={more}>
                {t("table.healthTab.checkHistory.showMore")}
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
    <ModalOverlay className="palette-overlay" isOpen isDismissable onOpenChange={onClose}>
      <Modal className="float dialog check-history-dialog">
        <Dialog className="palette-dialog dialog-framed">
          <div className="dialog-body">
            <Heading slot="title" level={2} tabIndex={-1} ref={heading}>
              {t("table.healthTab.checkHistory.title", { check: markedName(name) })}
            </Heading>
            {body}
            <div className="step-actions">
              <Button className="button" onPress={onClose}>
                {t("table.healthTab.checkHistory.close")}
              </Button>
            </div>
          </div>
          <DialogClose onClose={onClose} />
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
