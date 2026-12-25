/**
 * A task's history on its page: its attempts across its job's runs, newest first, a page at a
 * time, each opening that run's task page. Loaded on demand under the panel's eager heading.
 *
 * @packageDocumentation
 */
import { type JSX, type RefObject, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { ApiError } from "../api";
import { listTaskHistory, type RunOut, type TaskHistoryEntryOut } from "../api/jobs";
import { Unknown, When } from "../catalog/cells";
import { formatBytes } from "../catalog/format";
import { ReadFailed } from "../catalog/ReadFailed";
import { PendingButton } from "../shell/PendingButton";
import { useLaterPages } from "../shell/useLaterPages";
import { useResource } from "../shell/useResource";
import { versionsText } from "../shell/versions";
import { markedName } from "../shell/VisibleText";
import { problemText } from "../sign-in/messages";
import { statusOf, type StatusKind } from "../status/status";
import { StatusLabel } from "../status/StatusLabel";
import { formatDuration } from "./format";
import { taskPath } from "./paths";
import { Reading } from "./Reading";
import "./taskHistoryStrings";

/** Where the strings of the history are. */
const WORDS = "jobs.taskHistory";

/** The glyph of each status the interface has a word for; another shows as the server sent it. */
const STATUS_KINDS: Readonly<Record<string, StatusKind>> = {
  succeeded: "succeeded",
  failed: "failed",
  timed_out: "failed",
  lost: "failed",
  cancelled: "cancelled",
  released: "queued",
  running: "running",
};

/** The refusals the server words itself: an unknown job or task, an ambiguous job, a bad cursor. */
const WORDED = [404, 409, 422];

/** The figure columns, right-aligned, in order after the run, the attempt and the outcome. */
const FIGURES = ["duration", "memory", "cpu", "read"] as const;

/**
 * Whether an error is a refusal the server words itself, shown without Try again.
 *
 * @param error - What the read threw.
 * @returns True for 404, 409 and 422.
 */
function worded(error: unknown): boolean {
  return error instanceof ApiError && WORDED.includes(error.status);
}

/** Properties of {@link HistoryRow}. */
interface HistoryRowProps {
  /** The run's environment. */
  readonly environment: string;
  /** The id of the run whose task page this is. */
  readonly runId: string;
  /** The task's asset. */
  readonly asset: string;
  /** The attempt. */
  readonly entry: TaskHistoryEntryOut;
}

/**
 * One attempt: its run (when it started, opening that run's task page; this run's own attempts
 * are named so and open nothing), its number, its outcome as glyph and word, what it used and the
 * versions that ran it.
 * The row takes the focus by script after Show more.
 *
 * @param props - The attempt and where it is shown.
 * @param props.environment - The run's environment.
 * @param props.runId - The id of the run whose task page this is.
 * @param props.asset - The task's asset.
 * @param props.entry - The attempt.
 * @returns The row.
 */
function HistoryRow({ environment, runId, asset, entry }: HistoryRowProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const mine = entry.run_id === runId;
  const kind = statusOf(STATUS_KINDS, entry.status);
  const unmeasured = <Unknown words={t("jobs.attempts.notMeasured")} />;
  const bytes = (value: number | null): JSX.Element | string =>
    value === null ? unmeasured : formatBytes(value, i18n.language);
  const figures = {
    // Only a running attempt has not finished; one that ended without a known time (lost,
    // released) was not measured.
    duration:
      entry.duration_seconds === null ? (
        <Unknown
          words={t(
            entry.status === "running" ? "jobs.duration.notFinished" : "jobs.attempts.notMeasured",
          )}
        />
      ) : (
        formatDuration(entry.duration_seconds, t)
      ),
    memory: bytes(entry.peak_memory_bytes),
    cpu: entry.cpu_seconds === null ? unmeasured : formatDuration(entry.cpu_seconds, t),
    read: bytes(entry.bytes_read),
  };
  return (
    <tr tabIndex={-1}>
      <td className="one-line">
        {mine ? (
          <span className="row-name">{t(`${WORDS}.thisRun`)}</span>
        ) : (
          <Link className="row-name" to={taskPath(environment, entry.run_id, asset)}>
            <When iso={entry.started_at} never="" />
          </Link>
        )}
      </td>
      <td className="number">{entry.attempt}</td>
      <td>
        {kind === "other" ? (
          <StatusLabel kind={kind} value={entry.status} />
        ) : (
          <StatusLabel kind={kind} label={t(`jobs.attempts.outcomes.${entry.status}`)} />
        )}
      </td>
      {FIGURES.map((figure) => (
        <td key={figure} className="number">
          {figures[figure]}
        </td>
      ))}
      <td>{versionsText(entry, t) ?? t("jobs.attempts.noVersions")}</td>
      <td>
        {!mine && (
          <span className="chevron" aria-hidden="true">
            ›
          </span>
        )}
      </td>
    </tr>
  );
}

/** Properties of {@link TaskHistory}. */
export interface TaskHistoryProps {
  /** The run's environment. */
  readonly environment: string;
  /** The run whose task page this is; it names the job and its repository. */
  readonly run: RunOut;
  /** The task's asset. */
  readonly asset: string;
  /** The panel's heading (`tabIndex={-1}`), which takes the focus when a page fails or ends. */
  readonly heading: RefObject<HTMLHeadingElement | null>;
}

/**
 * The task's attempts across its job's runs, newest first, as the server lists them (each row
 * opens that run's task page), with Show more while the server has another page. Once a page
 * arrives, its first row takes the focus, or the panel's heading when it brought none and no
 * more, or failed. It says while the first page
 * reads, and that the task has not run before only when the server has no attempt at all. A
 * reader who may not read the environment's runs (403) is told why and whom to ask, with no Try
 * again; an unknown job or task (404, 409, 422) shows the server's sentence; any other failure
 * says why with Try again, which puts the focus on the heading while it reads again. The request
 * always names the run's repository, since several may run a job of the same name.
 *
 * @param props - The run, the task and the panel's heading.
 * @param props.environment - The run's environment.
 * @param props.run - The run, of a job.
 * @param props.asset - The task's asset.
 * @param props.heading - The panel's heading.
 * @returns The history.
 */
export default function TaskHistory({
  environment,
  run,
  asset,
  heading,
}: TaskHistoryProps): JSX.Element {
  const { t } = useTranslation();
  const { repository } = run;
  // The page reads this panel only for a run of a job.
  const job = run.job as string;
  const load = useCallback(
    () => listTaskHistory(environment, repository, job, asset),
    [environment, repository, job, asset],
  );
  const first = useResource(load);
  const readPage = useCallback(
    (cursor: string | null) => listTaskHistory(environment, repository, job, asset, cursor),
    [environment, repository, job, asset],
  );
  const { pages, cursor, loadingMore, laterError, holder, more, retry, retryMore } = useLaterPages(
    first,
    readPage,
    "tbody tr",
    heading,
  );
  const entries = pages.flatMap((page) => page.items);
  const refused = [first.failure, laterError].some(
    (error) => error instanceof ApiError && error.status === 403,
  );
  if (refused) {
    return <p>{t(`${WORDS}.refused`, { environment: markedName(environment) })}</p>;
  }
  if (first.data === undefined) {
    if (first.busy || first.error === null) {
      // Try again reads once more: it says so, rather than the failure, until the answer comes.
      return <Reading label={t("jobs.taskPage.loadingHistory")} />;
    }
    return worded(first.failure) ? (
      <p>{first.error}</p>
    ) : (
      <ReadFailed message={first.error} onRetry={retry} />
    );
  }
  let later: JSX.Element | null = null;
  if (laterError !== null) {
    later = worded(laterError) ? (
      <p>{problemText(t, laterError)}</p>
    ) : (
      <ReadFailed message={problemText(t, laterError)} onRetry={retryMore} />
    );
  } else if (cursor !== null) {
    later = (
      <div className="button-row">
        <PendingButton className="button" pending={loadingMore} onPress={more}>
          {t(`${WORDS}.showMore`)}
        </PendingButton>
      </div>
    );
  }
  return (
    <div ref={holder}>
      {entries.length > 0 && (
        <div
          className="list-scroll jobs-history-scroll"
          role="region"
          aria-label={t(`${WORDS}.region`, { asset })}
          // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
          tabIndex={0}
        >
          <table className="list">
            <thead>
              <tr>
                <th scope="col">{t(`${WORDS}.columns.run`)}</th>
                <th scope="col" className="number">
                  {t(`${WORDS}.columns.attempt`)}
                </th>
                <th scope="col">{t(`${WORDS}.columns.outcome`)}</th>
                {FIGURES.map((figure) => (
                  <th scope="col" key={figure} className="number">
                    {t(`${WORDS}.columns.${figure}`)}
                  </th>
                ))}
                <th scope="col">{t(`${WORDS}.columns.versions`)}</th>
                <th scope="col">
                  <span className="visually-hidden">{t("list.open")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {entries.map((entry) => (
                <HistoryRow
                  // A released claim gives its number back, so two attempts of a run may share
                  // it; their starts tell them apart.
                  key={`${entry.run_id} ${String(entry.attempt)} ${entry.started_at}`}
                  environment={environment}
                  runId={run.id}
                  asset={asset}
                  entry={entry}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {entries.length === 0 && cursor === null && <p>{t(`${WORDS}.none`)}</p>}
      {later}
    </div>
  );
}
