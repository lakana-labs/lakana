/**
 * The rows of a comparison table, read by the table's preview, in the shape the Compare page
 * shows them: a `lakana.compare` table pivoted to metrics by the values it is grouped by, and a
 * `lakana.compare_groups` table as one row per group.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";

import type { ResultPageOut } from "../api/table";
import "./compareStrings";

/** A value of a cell as the page shows it: a number, text, or null for SQL NULL. */
export type OutcomeValue = number | string | null;

/** One row of a pivoted `metrics` table: a metric of one prediction column, a value per head. */
interface MetricsRow {
  /** The metric's name. */
  readonly metric: string;
  /** The prediction column it judges. */
  readonly prediction: string;
  /** Its value under each head; undefined where the table has no row for that head. */
  readonly values: readonly (OutcomeValue | undefined)[];
  /** The rows it rests on under each head; undefined where the table has no row for it. */
  readonly rows: readonly (number | null | undefined)[];
}

/** A `metrics` table pivoted: the `by` values as heads, the metrics as rows. */
export interface MetricsTable {
  /** The distinct `by` values, first seen first, each joined with " · ". */
  readonly heads: readonly string[];
  /** One row per metric and prediction column, first seen first. */
  readonly rows: readonly MetricsRow[];
}

/** One group of a `groups` table, with the counts and figures `compare_groups` writes. */
export interface GroupRow {
  /** The group's `by` values, joined with " · ". */
  readonly group: string;
  /** The rows compared. */
  readonly rows: number | null;
  /** The rows whose outcome is still open. */
  readonly open: number | null;
  /** The rows whose outcome is missing. */
  readonly missing: number | null;
  /** The outcome's rate or mean. */
  readonly value: number | null;
  /** The difference from the control group; null for the control and a group of too few rows. */
  readonly difference: number | null;
  /** The interval's lower end; null without an interval. */
  readonly lower: number | null;
  /** The interval's upper end; null without an interval. */
  readonly upper: number | null;
  /** The difference relative to the control's value. */
  readonly relative: number | null;
  /** `ok` or `too_few`; an open list, kept as sent. */
  readonly state: string;
}

/** The text that joins a row's `by` values into one head or group. */
const JOINER = " · ";

/**
 * A cell as text, for a head or a name: SQL NULL as the word the grid uses.
 *
 * @param cell - The cell as the page sent it.
 * @returns Its text.
 */
function textOf(cell: unknown): string {
  if (cell === null || cell === undefined) {
    return "NULL";
  }
  return typeof cell === "string" ? cell : JSON.stringify(cell);
}

/**
 * A cell as a number: a JSON number, or a 64-bit integer or decimal the page sent as text.
 *
 * @param cell - The cell.
 * @returns The number, or null for SQL NULL and anything that is not a number.
 */
function numberOf(cell: unknown): number | null {
  if (typeof cell === "number") {
    return Number.isFinite(cell) ? cell : null;
  }
  if (typeof cell === "string" && cell.trim() !== "") {
    const number = Number(cell);
    return Number.isFinite(number) ? number : null;
  }
  return null;
}

/**
 * A cell as a value: a number where it is one, else its text; null for SQL NULL.
 *
 * @param cell - The cell.
 * @returns The value.
 */
function valueOf(cell: unknown): OutcomeValue {
  if (cell === null || cell === undefined) {
    return null;
  }
  return numberOf(cell) ?? textOf(cell);
}

/**
 * The cells of each row by column name.
 *
 * @param page - The page.
 * @returns A reader of one row's cell by name; undefined for a column the page lacks.
 */
function byName(page: ResultPageOut): (row: readonly unknown[], name: string) => unknown {
  const at = new Map(page.columns.map((column, index) => [column.name, index]));
  return (row, name) => {
    const index = at.get(name);
    return index === undefined ? undefined : row[index];
  };
}

/**
 * Pivots a `lakana.compare` table: one row per metric of each prediction column, one column per
 * distinct combination of its `by` values (Champion against Challenger when `by` is the pointer).
 *
 * @param page - The table's rows, as the preview read them.
 * @param by - The columns it is grouped by.
 * @returns The heads and the rows.
 */
export function metricsTable(page: ResultPageOut, by: readonly string[]): MetricsTable {
  const cell = byName(page);
  const heads: string[] = [];
  const rows = new Map<
    string,
    {
      metric: string;
      prediction: string;
      values: Map<string, OutcomeValue>;
      rows: Map<string, number | null>;
    }
  >();
  for (const row of page.rows) {
    const head = by.map((name) => textOf(cell(row, name))).join(JOINER);
    if (!heads.includes(head)) {
      heads.push(head);
    }
    const metric = textOf(cell(row, "metric"));
    const prediction = textOf(cell(row, "prediction"));
    const key = JSON.stringify([metric, prediction]);
    let entry = rows.get(key);
    if (entry === undefined) {
      entry = { metric, prediction, values: new Map(), rows: new Map() };
      rows.set(key, entry);
    }
    entry.values.set(head, valueOf(cell(row, "value")));
    entry.rows.set(head, numberOf(cell(row, "rows")));
  }
  return {
    heads,
    rows: [...rows.values()].map((entry) => ({
      metric: entry.metric,
      prediction: entry.prediction,
      values: heads.map((head) => (entry.values.has(head) ? entry.values.get(head) : undefined)),
      rows: heads.map((head) => (entry.rows.has(head) ? entry.rows.get(head) : undefined)),
    })),
  };
}

/**
 * Reads a `lakana.compare_groups` table: one row per group, its counts and figures as numbers.
 *
 * @param page - The table's rows, as the preview read them.
 * @param by - The columns it is grouped by, the group column among them.
 * @returns The groups, in the table's order.
 */
export function groupsTable(page: ResultPageOut, by: readonly string[]): readonly GroupRow[] {
  const cell = byName(page);
  return page.rows.map((row) => ({
    group: by.map((name) => textOf(cell(row, name))).join(JOINER),
    rows: numberOf(cell(row, "rows")),
    open: numberOf(cell(row, "open")),
    missing: numberOf(cell(row, "missing")),
    value: numberOf(cell(row, "value")),
    difference: numberOf(cell(row, "difference")),
    lower: numberOf(cell(row, "lower")),
    upper: numberOf(cell(row, "upper")),
    relative: numberOf(cell(row, "relative")),
    state: textOf(cell(row, "state")),
  }));
}

/** The comparison states with a word of their own. */
export const COMPARISON_STATES: ReadonlySet<string> = new Set(["ok", "too_few"]);

/**
 * A comparison state in words: `ok` is "Enough rows", `too_few` "Too few rows to compare", and
 * any other state as the table holds it.
 *
 * @param t - The translation function.
 * @param state - The state.
 * @returns The words.
 */
export function comparisonStateWord(t: TFunction, state: string): string {
  return COMPARISON_STATES.has(state) ? t(`models.compare.outcomes.states.${state}`) : state;
}
