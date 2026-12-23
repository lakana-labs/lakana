/**
 * The Compare page's outcomes: the tables downstream of a model that the team's own assets write
 * with `lakana.compare` and `lakana.compare_groups`, one panel each. Show reads a table's first
 * 100 rows with its preview, as the person, so masks and row filters apply; numbers only.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";
import { type JSX, type ReactNode, useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router";

import { listComparisons, type ModelComparisonOut, type ModelRef } from "../api/models";
import type { ResultPageOut } from "../api/table";
import { Unknown } from "../catalog/cells";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { splitDotted, tablePath } from "../catalog/paths";
import { ReadFailed } from "../catalog/ReadFailed";
import { usePreview } from "../catalog/table/usePreview";
import { DOCS_URL } from "../shell/docs";
import { PendingButton } from "../shell/PendingButton";
import { useResource } from "../shell/useResource";
import { pageCells, ResultNotes } from "../shell/ResultGrid";
import { markedText, VisibleText } from "../shell/VisibleText";
import { StatusLabel } from "../status/StatusLabel";
import { TableLink } from "./frame";
import {
  COMPARISON_STATES,
  comparisonStateWord,
  groupsTable,
  metricsTable,
  type OutcomeValue,
} from "./outcomes";
import "./compareStrings";

/** The rows a preview reads at most; a page of this many may not be the whole table. */
const PREVIEW_ROWS = 100;

/** How long Show waits before it says in words that it is still reading. */
const WAIT_WORDS_MS = 1_000;

/** The kinds of comparison the page knows how to show. */
const KINDS: ReadonlySet<string> = new Set(["metrics", "groups"]);

/** Where the reference explains how to write each kind of comparison. */
const HOW_TO = {
  metrics: `${DOCS_URL}reference/models/#comparing-versions`,
  groups: `${DOCS_URL}reference/models/#comparing-the-groups`,
} as const;

/**
 * A comparison state as a pill with its glyph: Enough rows is well, Too few rows to compare
 * warns (the group has no interval to go by), and a state a newer helper writes is shown as the
 * table holds it, with the glyph of a state the interface does not know.
 *
 * @param props - The state.
 * @param props.state - The state as the table holds it.
 * @returns The pill.
 */
export function ComparisonState({ state }: { readonly state: string }): JSX.Element {
  const { t } = useTranslation();
  if (!COMPARISON_STATES.has(state)) {
    return <StatusLabel kind="other" value={state} />;
  }
  return (
    <StatusLabel
      kind={state === "ok" ? "succeeded" : "warning"}
      label={comparisonStateWord(t, state)}
    />
  );
}

/** How the page writes numbers: the language's, tabular, at most four decimals. */
type Numbers = Intl.NumberFormat;

/**
 * A number for a cell, or a dash with words for none.
 *
 * @param numbers - The format.
 * @param value - The number, or null.
 * @param none - What a screen reader hears for none.
 * @returns The cell's content.
 */
function numberCell(numbers: Numbers, value: number | null | undefined, none: string): ReactNode {
  return value === null || value === undefined ? <Unknown words={none} /> : numbers.format(value);
}

/**
 * A metric's value for a cell: a number formatted, text as held, SQL NULL as a dash.
 *
 * @param numbers - The format.
 * @param value - The value; undefined where the table has no row for the head.
 * @param none - What a screen reader hears for none.
 * @returns The cell's content.
 */
function valueCell(numbers: Numbers, value: OutcomeValue | undefined, none: string): ReactNode {
  if (typeof value === "string") {
    return <VisibleText text={value} />;
  }
  return numberCell(numbers, value, none);
}

/**
 * The word for a masked cell, with what a screen reader hears.
 *
 * @param t - The translation function.
 * @returns The cell's content.
 */
function maskedCell(t: TFunction): ReactNode {
  return (
    <span className="value-marker">
      <span aria-hidden="true">{t("models.compare.outcomes.masked")}</span>
      <span className="visually-hidden">{t("models.compare.outcomes.maskedWords")}</span>
    </span>
  );
}

/** Properties of the two tables of rows. */
interface RowsProps {
  /** The table's name. */
  readonly table: string;
  /** The rows the preview read. */
  readonly page: ResultPageOut;
  /** The columns the table is grouped by. */
  readonly by: readonly string[];
  /** The columns masked for the person. */
  readonly masked: ReadonlySet<string>;
}

/**
 * A `metrics` table pivoted: a row per metric of each prediction column, a value and its rows
 * under each distinct combination of the `by` values.
 *
 * @param props - The table and its rows.
 * @param props.table - The table's name.
 * @param props.page - The rows.
 * @param props.by - The `by` columns.
 * @param props.masked - The masked columns.
 * @returns The table.
 */
function MetricsRows({ table, page, by, masked }: RowsProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const numbers = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 4 });
  const pivot = metricsTable(page, by);
  const none = t("models.compare.outcomes.noValue");
  // A masked `by` column masks every head: the values under it are the mask's, not the groups'.
  const maskedBy = by.some((name) => masked.has(name));
  const maskedWord = t("models.compare.outcomes.masked");
  return (
    <div className="list-scroll compare-scroll">
      <table
        className="list list-static"
        aria-label={t("models.compare.outcomes.metricsRegion", { table: markedText(table) })}
      >
        <thead>
          <tr>
            <th scope="col">{t("models.compare.outcomes.metric")}</th>
            <th scope="col">{t("models.compare.outcomes.prediction")}</th>
            {pivot.heads.map((head) => (
              <th key={head} scope="col" className="number">
                {maskedBy ? maskedCell(t) : <VisibleText text={head} />}
              </th>
            ))}
            {pivot.heads.map((head) => (
              <th key={`rows ${head}`} scope="col" className="number">
                {t("models.compare.outcomes.rowsOf", {
                  head: maskedBy ? maskedWord : markedText(head),
                })}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {pivot.rows.map((row) => (
            <tr key={JSON.stringify([row.metric, row.prediction])}>
              <th scope="row">
                <span className="row-name">
                  {masked.has("metric") ? maskedCell(t) : <VisibleText text={row.metric} />}
                </span>
              </th>
              <td>
                {masked.has("prediction") ? maskedCell(t) : <VisibleText text={row.prediction} />}
              </td>
              {row.values.map((value, at) => (
                <td key={pivot.heads[at]} className="number">
                  {masked.has("value") ? maskedCell(t) : valueCell(numbers, value, none)}
                </td>
              ))}
              {row.rows.map((count, at) => (
                <td key={`rows ${String(pivot.heads[at])}`} className="number">
                  {masked.has("rows") ? maskedCell(t) : numberCell(numbers, count, none)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The figures of a group, in the order the table shows them. */
const FIGURES = ["rows", "open", "missing", "value", "difference"] as const;

/**
 * A `groups` table: a row per group with the rows compared, still open and missing, the value,
 * the difference with its interval, the relative difference and the state. A group of too few
 * rows has no interval, and says so.
 *
 * @param props - The table and its rows.
 * @param props.table - The table's name.
 * @param props.page - The rows.
 * @param props.by - The `by` columns, the group column among them.
 * @param props.masked - The masked columns.
 * @returns The table.
 */
function GroupsRows({ table, page, by, masked }: RowsProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const numbers = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 4 });
  const percent = new Intl.NumberFormat(i18n.language, {
    style: "percent",
    maximumFractionDigits: 2,
  });
  const none = t("models.compare.outcomes.noValue");
  const figure = (name: string, value: number | null): ReactNode =>
    masked.has(name) ? maskedCell(t) : numberCell(numbers, value, none);
  const maskedBy = by.some((name) => masked.has(name));
  return (
    <div className="list-scroll compare-scroll">
      <table
        className="list list-static"
        aria-label={t("models.compare.outcomes.groupsRegion", { table: markedText(table) })}
      >
        <thead>
          <tr>
            <th scope="col">{t("models.compare.outcomes.group")}</th>
            {FIGURES.map((name) => (
              <th key={name} scope="col" className="number">
                {t(`models.compare.outcomes.${name}`)}
              </th>
            ))}
            <th scope="col" className="number">
              {t("models.compare.outcomes.interval")}
            </th>
            <th scope="col" className="number">
              {t("models.compare.outcomes.relative")}
            </th>
            <th scope="col">{t("models.compare.outcomes.state")}</th>
          </tr>
        </thead>
        <tbody>
          {groupsTable(page, by).map((group, index) => (
            // Two rows of a table may name the same group; their place tells them apart.
            <tr key={index}>
              <th scope="row">
                <span className="row-name">
                  {maskedBy ? maskedCell(t) : <VisibleText text={group.group} />}
                </span>
              </th>
              {FIGURES.map((name) => (
                <td key={name} className="number">
                  {figure(name, group[name])}
                </td>
              ))}
              <td className="number one-line">
                {masked.has("lower") || masked.has("upper") ? (
                  maskedCell(t)
                ) : group.lower === null || group.upper === null ? (
                  <Unknown words={t("models.compare.outcomes.noInterval")} />
                ) : (
                  t("models.compare.outcomes.intervalValue", {
                    lower: numbers.format(group.lower),
                    upper: numbers.format(group.upper),
                  })
                )}
              </td>
              <td className="number">
                {masked.has("relative") ? (
                  maskedCell(t)
                ) : group.relative === null ? (
                  <Unknown words={none} />
                ) : (
                  percent.format(group.relative)
                )}
              </td>
              <td>
                {masked.has("state") ? maskedCell(t) : <ComparisonState state={group.state} />}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Properties of {@link Rows}. */
interface TableRowsProps {
  /** The environment. */
  readonly environment: string;
  /** The comparison table. */
  readonly comparison: ModelComparisonOut;
  /** The table's namespace and name. */
  readonly parts: { readonly namespace: string; readonly name: string };
  /** Tells the panel whether the rows are still being read. */
  readonly onBusy: (busy: boolean) => void;
  /** Reads the list of tables again, after a table turned out to be gone. */
  readonly onRefresh: () => void;
}

/**
 * Reads a comparison table's first 100 rows with its preview while shown, and shows them in the
 * table's shape; a person who may not run queries gets the reason and the next step, and a
 * table that is gone since the list was read says so.
 *
 * @param props - The table and the panel's callbacks.
 * @param props.environment - The environment.
 * @param props.comparison - The comparison table.
 * @param props.parts - Its namespace and name.
 * @param props.onBusy - Tells the panel whether the rows are being read.
 * @param props.onRefresh - Reads the list again.
 * @returns The rows, or why they are not shown.
 */
function Rows({ environment, comparison, parts, onBusy, onRefresh }: TableRowsProps): JSX.Element {
  const { t } = useTranslation();
  const preview = usePreview({ environment, ...parts });
  const busy = preview.phase === "checking" || preview.phase === "waiting";
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    onBusy(busy);
    if (!busy) {
      return undefined;
    }
    const timer = setTimeout(() => {
      setSlow(true);
    }, WAIT_WORDS_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [busy, onBusy]);
  if (preview.phase === "not_allowed") {
    return (
      <div className="second">
        <p>{t("models.compare.outcomes.notAllowed", { environment: markedText(environment) })}</p>
        <p>{t("models.compare.outcomes.notAllowedNext")}</p>
      </div>
    );
  }
  if (preview.phase === "failed") {
    return preview.refusal === 404 ? (
      <p className="step-error" role="alert">
        {t("models.compare.outcomes.gone")}{" "}
        <button type="button" className="link-button" onClick={onRefresh}>
          {t("models.compare.outcomes.refresh")}
        </button>
      </p>
    ) : (
      <p className="step-error" role="alert">
        {t("models.compare.outcomes.failed", { error: preview.error ?? "" })}
      </p>
    );
  }
  if (busy || preview.page === null) {
    return (
      <p role="status" className="second">
        {slow ? t("models.compare.outcomes.readingSlow") : t("models.compare.outcomes.reading")}
      </p>
    );
  }
  const page = preview.page;
  const masked = new Set(
    (page.masked_columns ?? [])
      .filter((column) => column.table === comparison.table)
      .map((column) => column.column),
  );
  const cut = page.rows.length < page.row_count || page.row_count >= PREVIEW_ROWS;
  if (page.row_count === 0) {
    return <p className="second">{t("models.compare.outcomes.empty")}</p>;
  }
  const props = { table: comparison.table, page, by: comparison.by, masked };
  return (
    <>
      <ResultNotes page={page} cells={pageCells(page, t)} own={comparison.table} />
      {(page.masked_columns === null || page.masked_columns_cut > 0) && (
        <p className="second">{t("models.compare.outcomes.masksUnknown")}</p>
      )}
      {cut && (
        <p className="second">
          {t("models.compare.outcomes.firstRows")}{" "}
          <Link to={tablePath(environment, parts.namespace, parts.name, "preview")}>
            {t("models.compare.outcomes.openPreview", { table: markedText(comparison.table) })}
          </Link>
        </p>
      )}
      {comparison.kind === "metrics" ? <MetricsRows {...props} /> : <GroupsRows {...props} />}
    </>
  );
}

/** Properties of {@link ComparisonPanel}. */
interface ComparisonPanelProps {
  /** The environment. */
  readonly environment: string;
  /** The comparison table. */
  readonly comparison: ModelComparisonOut;
  /** Reads the list of tables again. */
  readonly onRefresh: () => void;
}

/**
 * One comparison table: its name (a link to its Catalog page) and kind, and Show, which reads
 * its rows. A kind the page does not know is shown by its table only.
 *
 * @param props - The table.
 * @param props.environment - The environment.
 * @param props.comparison - The comparison table.
 * @param props.onRefresh - Reads the list again.
 * @returns The panel.
 */
function ComparisonPanel({
  environment,
  comparison,
  onRefresh,
}: ComparisonPanelProps): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const parts = splitDotted(comparison.table);
  const known = KINDS.has(comparison.kind) && parts !== null;
  return (
    <section className="compare-outcome" aria-labelledby={heading}>
      <div className="panel-head">
        <h3 className="panel-title" id={heading}>
          <TableLink environment={environment} dotted={comparison.table} />
        </h3>
        {known && (
          <PendingButton
            className="button"
            pending={shown && busy}
            aria-expanded={shown}
            aria-label={t(
              shown ? "models.compare.outcomes.hideTable" : "models.compare.outcomes.showTable",
              { table: markedText(comparison.table) },
            )}
            onPress={() => {
              setShown((was) => !was);
              setBusy(false);
            }}
          >
            {shown ? t("models.compare.outcomes.hide") : t("models.compare.outcomes.show")}
          </PendingButton>
        )}
      </div>
      <p className="second">
        {KINDS.has(comparison.kind) ? (
          t(`models.compare.outcomes.kind.${comparison.kind}`)
        ) : (
          <>
            <StatusLabel kind="other" value={comparison.kind} />{" "}
            {t("models.compare.outcomes.unknownKind")}
          </>
        )}
      </p>
      {known && shown && (
        <Rows
          environment={environment}
          comparison={comparison}
          parts={parts}
          onBusy={setBusy}
          onRefresh={onRefresh}
        />
      )}
    </section>
  );
}

/**
 * The outcomes on the Compare page: the model's comparison tables the person may read, one panel
 * each; what to write when none is found; and a note when the server's search stopped at its cap.
 *
 * @param props - The model.
 * @param props.modelRef - The model.
 * @returns The section.
 */
export function OutcomeComparison({ modelRef: ref }: { readonly modelRef: ModelRef }): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  const load = useCallback(() => listComparisons(ref), [ref]);
  const resource = useResource(load);
  const found = resource.data;
  const { hash } = useLocation();
  const section = useRef<HTMLElement>(null);
  const listed = found !== undefined;
  useEffect(() => {
    // The A/B test page links here: once the tables are listed, bring them into view.
    if (listed && hash === "#outcomes") {
      section.current?.scrollIntoView({ block: "start" });
    }
  }, [listed, hash]);
  let body: ReactNode;
  if (found === undefined) {
    body =
      resource.error === null ? (
        <ListSkeleton />
      ) : (
        <ReadFailed message={resource.error} onRetry={resource.reload} />
      );
  } else if (found.items.length === 0) {
    body = (
      <div>
        <p>{t("models.compare.outcomes.none")}</p>
        <p>{t("models.compare.outcomes.noneHow")}</p>
        <p className="button-row">
          <a href={HOW_TO.metrics}>{t("models.compare.outcomes.howMetrics")}</a>
          <a href={HOW_TO.groups}>{t("models.compare.outcomes.howGroups")}</a>
        </p>
      </div>
    );
  } else {
    body = (
      <div className="compare-outcomes">
        {found.items.map((comparison) => (
          <ComparisonPanel
            key={comparison.table}
            environment={ref.environment}
            comparison={comparison}
            onRefresh={resource.reload}
          />
        ))}
      </div>
    );
  }
  return (
    <section ref={section} className="flat-panel" id="outcomes" aria-labelledby={heading}>
      <div className="panel-head">
        <h2 className="panel-title" id={heading}>
          {t("models.compare.outcomes.title")}
        </h2>
      </div>
      <p className="second">{t("models.compare.outcomes.line")}</p>
      {found?.truncated === true && (
        <p className="panel-note">{t("models.compare.outcomes.truncated")}</p>
      )}
      {body}
    </section>
  );
}
