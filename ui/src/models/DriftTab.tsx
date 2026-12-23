/**
 * A model version's Drift tab: how its newest scoring run compared, in one line; that run's
 * results, a column and a segment at a time, filtered by kind and state, each with its new and
 * usual values and a fired one's alert; and a column's history of 30 days, in place.
 *
 * @remarks
 * Whoever may read the model sees every result with its values: a value a policy restricted for
 * the training or scoring read was never stored. A table the reader may not read is not named.
 * @packageDocumentation
 */
import i18next from "i18next";
import { Fragment, type JSX, useCallback, useId, useState } from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";

import {
  type DriftFilter,
  listDrift,
  type ModelDriftOut,
  type ModelRef,
  type ModelVersionOut,
} from "../api/models";
import { ApiError } from "../api/client";
import { Unknown, When } from "../catalog/cells";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { bandWords, observedWords, reasonWord } from "../catalog/table/health";
import "../catalog/table/tableStrings";
import { useCursorPages } from "../catalog/views/useCursorPages";
import { ViewList } from "../catalog/views/ViewList";
import { ChoiceMenu } from "../shell/ChoiceMenu";
import { PendingButton } from "../shell/PendingButton";
import { markedText, VisibleText } from "../shell/VisibleText";
import { StatusLabel } from "../status/StatusLabel";
import { HeadRow, RunLink } from "./frame";
import {
  DriftKindWord,
  DriftResultState,
  DriftState,
  driftKindWord,
  MeasureWord,
  ReferenceWord,
} from "./words";
import "./versionStrings";

/** The strings of the tab. */
const D = "models.drift";

/** How far back a column's history reaches, in days. */
const HISTORY_DAYS = 30;

/** The kinds the filter offers; the server takes only these. */
const KINDS = ["feature", "prediction"] as const;

/** The states the filter offers; the server takes only these. */
const STATES = ["fired", "ok", "no_history", "no_metrics"] as const;

/** The choice of a filter that leaves it off. */
const ALL = "all";

/**
 * Why a drift result holds no figures, in words: the Models area's own reasons, then a Health
 * tab's (a column that changed type), else the reason as sent with the glyph of a state the
 * interface does not know.
 *
 * @param props - The reason.
 * @param props.reason - The reason as the server sent it.
 * @returns The words.
 */
export function DriftReason({ reason }: { readonly reason: string }): JSX.Element {
  const { t } = useTranslation();
  const key = `models.words.reason.${reason}`;
  const word = i18next.exists(key) ? t(key) : reasonWord(reason, t);
  return word === null ? <StatusLabel kind="other" value={reason} /> : <VisibleText text={word} />;
}

/**
 * A segment of a prediction column split by `by:`, as `horizon 3`; null without one.
 *
 * @param segment - The segment's values.
 * @returns The text, its values as sent.
 */
function segmentText(segment: Readonly<Record<string, unknown>> | null): string | null {
  if (segment === null) {
    return null;
  }
  return Object.entries(segment)
    .map(([key, value]) => `${key} ${typeof value === "string" ? value : JSON.stringify(value)}`)
    .join(", ");
}

/**
 * A result's new values in words: the reason it holds none, or the PSI and the median or most
 * common value, as the Health tab writes a drift signal's.
 *
 * @param props - The result.
 * @param props.result - The result.
 * @returns The words.
 */
function NewValue({ result }: { readonly result: ModelDriftOut }): JSX.Element {
  const { t, i18n } = useTranslation();
  const observed = result.observed;
  if (observed === null) {
    return <Unknown words={t("models.version.notKnown")} />;
  }
  const reason = observed["reason"];
  return typeof reason === "string" ? (
    <DriftReason reason={reason} />
  ) : (
    <VisibleText text={observedWords("drift", observed, t, i18n.language)} />
  );
}

/**
 * A result's usual values in words, and what they were taken from.
 *
 * @param props - The result.
 * @param props.result - The result.
 * @returns The words.
 */
function UsualValue({ result }: { readonly result: ModelDriftOut }): JSX.Element {
  const { t, i18n } = useTranslation();
  const band = result.band;
  if (band === null) {
    return <Unknown words={t("models.version.notKnown")} />;
  }
  const reference = band["reference"];
  const values = Object.fromEntries(Object.entries(band).filter(([key]) => key !== "reference"));
  return (
    <span className="models-usual">
      <VisibleText text={bandWords("drift", values, result.observed, t, i18n.language)} />
      {typeof reference === "string" && (
        <span className="second">
          <ReferenceWord reference={reference} />
        </span>
      )}
    </span>
  );
}

/**
 * One result's cells after its column: kind, segment, state, measure, new and usual values.
 *
 * @param props - The result.
 * @param props.result - The result.
 * @returns The cells.
 */
function ResultCells({ result }: { readonly result: ModelDriftOut }): JSX.Element {
  const { t } = useTranslation();
  const segment = segmentText(result.segment);
  return (
    <>
      <td>
        <DriftKindWord kind={result.kind} />
      </td>
      <td>
        {segment === null ? (
          <Unknown words={t("models.version.notKnown")} />
        ) : (
          <VisibleText text={segment} />
        )}
      </td>
      <td>
        <DriftResultState state={result.state} />
      </td>
      <td>
        {result.measure === null ? (
          <Unknown words={t("models.version.notKnown")} />
        ) : (
          <MeasureWord measure={result.measure} />
        )}
      </td>
      <td>
        <NewValue result={result} />
      </td>
      <td>
        <UsualValue result={result} />
      </td>
    </>
  );
}

/**
 * The heads of the cells {@link ResultCells} renders.
 *
 * @param t - The translation function.
 * @returns The heads.
 */
function resultHeads(t: ReturnType<typeof useTranslation>["t"]): { label: string }[] {
  return [
    { label: t(`${D}.kind`) },
    { label: t(`${D}.segment`) },
    { label: t(`${D}.state`) },
    { label: t(`${D}.measure`) },
    { label: t(`${D}.new`) },
    { label: t(`${D}.usual`) },
  ];
}

/** Properties of {@link ColumnHistory}. */
interface ColumnHistoryProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version. */
  readonly version: number;
  /** The column. */
  readonly column: string;
}

/**
 * A column's results of the last 30 days, newest first, a page at a time.
 *
 * @param props - The model, the version and the column.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @param props.column - The column.
 * @returns The history.
 */
function ColumnHistory({ modelRef: ref, version, column }: ColumnHistoryProps): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(
    (cursor: string | null) => listDrift(ref, { version, column, days: HISTORY_DAYS }, cursor),
    [ref, version, column],
  );
  const pages = useCursorPages(`history/${column}`, load);
  const items = pages.items;
  if (items === undefined) {
    return pages.error === null ? (
      <ListSkeleton />
    ) : (
      <ReadFailed message={pages.error} onRetry={pages.reload} />
    );
  }
  if (items.length === 0) {
    return <p className="second">{t(`${D}.noHistory`)}</p>;
  }
  return (
    <div className="models-history">
      <p className="second">{t(`${D}.historyNote`)}</p>
      <table
        className="list list-static"
        aria-label={t(`${D}.historyOf`, { column: markedText(column) })}
      >
        <thead>
          <HeadRow
            columns={[{ label: t(`${D}.judged`) }, { label: t(`${D}.run`) }, ...resultHeads(t)]}
          />
        </thead>
        <tbody>
          {items.map((result) => (
            <tr key={result.id}>
              <td className="one-line">
                <When iso={result.observed_at} never="" />
              </td>
              <td>
                <RunLink environment={ref.environment} runId={result.run_id} />
              </td>
              <ResultCells result={result} />
            </tr>
          ))}
        </tbody>
      </table>
      {pages.error !== null && (
        <p className="step-error" role="alert">
          {pages.error}
        </p>
      )}
      {pages.hasMore && (
        <PendingButton
          className="button"
          pending={pages.busy}
          onPress={() => {
            void pages.loadMore();
          }}
        >
          {t(`${D}.showMore`)}
        </PendingButton>
      )}
    </div>
  );
}

/** Properties of {@link ResultRows}. */
interface ResultRowsProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The result. */
  readonly result: ModelDriftOut;
  /** How many columns the list has, for the rows below the result's. */
  readonly span: number;
}

/**
 * One result's row, its alert below it when it fired, and its column's history below that while
 * it is open.
 *
 * @param props - The model, the result and the list's width.
 * @param props.modelRef - The model.
 * @param props.result - The result.
 * @param props.span - How many columns the list has.
 * @returns The rows.
 */
function ResultRows({ modelRef: ref, result, span }: ResultRowsProps): JSX.Element {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const id = useId();
  const column = markedText(result.column);
  return (
    <Fragment>
      <tr>
        <td>
          <Button
            className="link-button"
            aria-expanded={open}
            {...(open ? { "aria-controls": id } : {})}
            aria-label={t(open ? `${D}.hideHistoryOf` : `${D}.historyOf`, { column })}
            onPress={() => {
              setOpen(!open);
            }}
          >
            <VisibleText text={result.column} />
          </Button>
        </td>
        <ResultCells result={result} />
      </tr>
      {result.alert !== null && (
        <tr className="models-alert-row">
          <td colSpan={span}>
            <VisibleText text={result.alert} />
          </td>
        </tr>
      )}
      {open && (
        <tr id={id} className="models-history-row">
          <td colSpan={span}>
            <ColumnHistory modelRef={ref} version={result.version} column={result.column} />
          </td>
        </tr>
      )}
    </Fragment>
  );
}

/** A day, in milliseconds. */
const DAY = 24 * 60 * 60 * 1000;

/** How far back the drift route reads when it is not told: its own default. */
const DEFAULT_DAYS = 30;

/**
 * How many days back reach a run judged at a time: none past the route's default (which may be
 * shorter where the platform keeps less), else the days since then and one more, for a clock
 * that runs behind the server's.
 *
 * @param checkedAt - When the run was judged.
 * @param now - The time now, in milliseconds.
 * @returns The days, or undefined for the route's default.
 */
function daysReaching(checkedAt: string, now: number): number | undefined {
  const days = Math.ceil((now - Date.parse(checkedAt)) / DAY) + 1;
  return days > DEFAULT_DAYS ? days : undefined;
}

/**
 * Reads a page of drift results; a day less when the platform keeps fewer days than asked
 * (`drift_days_out_of_range`), as the extra day for the clock can reach past them.
 *
 * @param ref - The model.
 * @param filter - The filter, with its days.
 * @param cursor - The page's cursor.
 * @returns The page.
 */
async function listDriftWithin(
  ref: ModelRef,
  filter: DriftFilter,
  cursor: string | null,
): ReturnType<typeof listDrift> {
  try {
    return await listDrift(ref, filter, cursor);
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.code === "drift_days_out_of_range" &&
      filter.days !== undefined
    ) {
      return listDrift(ref, { ...filter, days: filter.days - 1 }, cursor);
    }
    throw error;
  }
}

/** Properties of {@link NewestRun}. */
interface NewestRunProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version. */
  readonly version: number;
  /** The newest scoring run. */
  readonly runId: string;
  /** When it judged the version. */
  readonly checkedAt: string;
}

/**
 * The newest run's results, a page at a time, with the kind and state filters; a change of
 * filter reads them again from the first page.
 *
 * @param props - The model, the version and the run.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @param props.runId - The run.
 * @param props.checkedAt - When it judged the version: the read reaches back that far, as the
 *   summary has no period and the route reads 30 days unless told.
 * @returns The panel.
 */
function NewestRun({ modelRef: ref, version, runId, checkedAt }: NewestRunProps): JSX.Element {
  const { t } = useTranslation();
  const [kind, setKind] = useState<string>(ALL);
  const [state, setState] = useState<string>(ALL);
  const heading = useId();
  const load = useCallback(
    (cursor: string | null) => {
      const filter: DriftFilter = { version };
      if (kind !== ALL) {
        filter.kind = kind;
      }
      if (state !== ALL) {
        filter.state = state;
      }
      filter.runId = runId;
      const days = daysReaching(checkedAt, Date.now());
      if (days !== undefined) {
        filter.days = days;
      }
      return listDriftWithin(ref, filter, cursor);
    },
    [ref, version, runId, checkedAt, kind, state],
  );
  const pages = useCursorPages(`newest/${kind}/${state}`, load);
  const items = pages.items ?? [];
  const filtered = kind !== ALL || state !== ALL;
  const heads = [{ label: t(`${D}.column`) }, ...resultHeads(t)];
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <ViewList
        pages={pages}
        rowCount={items.length}
        empty={t(filtered ? `${D}.noMatch` : `${D}.none`)}
        region={t(`${D}.newest`)}
        scroll="models-drift-scroll"
        toolbar={{
          count: D,
          heading: t(`${D}.newest`),
          headingId: heading,
          filters: (
            <>
              <ChoiceMenu
                className="models-filter"
                label={t(`${D}.kind`)}
                choices={[
                  { id: ALL, text: t(`${D}.allKinds`) },
                  ...KINDS.map((each) => ({ id: each, text: driftKindWord(t, each) })),
                ]}
                selected={kind}
                onChoose={setKind}
              />
              <ChoiceMenu
                className="models-filter"
                label={t(`${D}.state`)}
                choices={[
                  { id: ALL, text: t(`${D}.allStates`) },
                  ...STATES.map((each) => ({ id: each, text: t(`models.words.drift.${each}`) })),
                ]}
                selected={state}
                onChoose={setState}
              />
            </>
          ),
        }}
        head={<HeadRow columns={heads} />}
      >
        {items.map((result) => (
          <ResultRows key={result.id} modelRef={ref} result={result} span={heads.length} />
        ))}
      </ViewList>
    </section>
  );
}

/** Properties of {@link DriftTab}. */
export interface DriftTabProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version, as read for the page. */
  readonly version: ModelVersionOut;
}

/**
 * Renders the summary of the newest scoring run, then its results; a version never scored says
 * so and reads nothing more.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The tab.
 */
export function DriftTab({ modelRef: ref, version }: DriftTabProps): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  const drift = version.drift;
  return (
    <div className="panel-stack">
      <section className="flat-panel" aria-labelledby={heading}>
        <h2 className="panel-title" id={heading}>
          {t(`${D}.summary`)}
        </h2>
        {drift === null ? (
          <p className="second">{t(`${D}.never`)}</p>
        ) : (
          <p className="models-drift">
            <DriftState summary={drift} />
            {drift.fired > 0 && <span>{t("models.overview.fired", { count: drift.fired })}</span>}
            <span>
              {t(`${D}.checked`)} <When iso={drift.checked_at} never="" />
            </span>
            <RunLink environment={ref.environment} runId={drift.run_id} />
          </p>
        )}
      </section>
      {drift !== null && drift.run_id === null && <p className="second">{t(`${D}.noRun`)}</p>}
      {drift?.run_id != null && (
        <NewestRun
          modelRef={ref}
          version={version.version}
          runId={drift.run_id}
          checkedAt={drift.checked_at}
        />
      )}
    </div>
  );
}
