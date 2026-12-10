/**
 * The words the Health tab has for the server's values: a check's outcome and its glyph, a
 * signal's kind and its state, and the server's own value, marked, for one it has no word for.
 *
 * @packageDocumentation
 */
import type { ReactNode } from "react";

import { VisibleText } from "../../shell/VisibleText";
import type { StatusKind } from "../../status/status";

/** The glyph of each check outcome the server sends. */
export const OUTCOME_GLYPHS: Readonly<Record<string, StatusKind>> = {
  passed: "succeeded",
  failed: "failed",
  errored: "failed",
  warned: "warning",
};

/** The kinds of signal the interface has a word for. */
export const SIGNAL_NAMES = ["freshness", "volume", "null_rate", "range", "schema", "drift"];

/** The states of a signal the interface has a word for. */
export const SIGNAL_STATES = ["ok", "fired", "no_history", "no_metrics", "off"];

/**
 * A word the interface has for a server value, else the server's value with its invisible
 * characters marked.
 *
 * @param known - The values the interface has a word for.
 * @param value - The server's value.
 * @param word - The word for a known value.
 * @returns The word or the value.
 */
export function wordOr(
  known: readonly string[],
  value: string,
  word: (value: string) => string,
): ReactNode {
  return known.includes(value) ? word(value) : <VisibleText text={value} />;
}

/**
 * The word a list sorts a server value by: the interface's word, else the value itself.
 *
 * @param known - The values the interface has words for.
 * @param value - The server's value.
 * @param word - The word of a known value.
 * @returns The text.
 */
export function wordText(
  known: readonly string[],
  value: string,
  word: (value: string) => string,
): string {
  return known.includes(value) ? word(value) : value;
}
