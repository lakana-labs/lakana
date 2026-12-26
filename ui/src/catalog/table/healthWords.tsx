/**
 * The words the Health tab has for the server's values: a check's outcome and its glyph, a
 * signal's kind and its state, and the server's own value, marked, for one it has no word for.
 *
 * @packageDocumentation
 */
import i18next, { type TFunction } from "i18next";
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

/**
 * A word the interface has for a server value, else the server's value with its invisible
 * characters marked.
 *
 * @param t - The translation function.
 * @param key - The translation key of the value's word.
 * @param value - The server's value.
 * @returns The word or the value.
 */
export function wordOr(t: TFunction, key: string, value: string): ReactNode {
  return i18next.exists(key) ? t(key) : <VisibleText text={value} />;
}
