/**
 * The word for a value the server sent, from a list that grows.
 *
 * @packageDocumentation
 */
import i18next, { type TFunction } from "i18next";

import { markedText } from "../shell/VisibleText";

/**
 * The interface's word for a server value, or the value as sent when it has none: a list of
 * values that grows is open (#964), so a value a newer server adds is shown by its code, never as
 * a translation key. The value itself never goes through `t()`, so nothing in it is interpolated
 * or nested; its hidden characters are marked.
 *
 * @param t - The translation function.
 * @param key - The translation key of the value's word, such as `jobs.trigger.schedule`.
 * @param value - The value as the server sent it.
 * @param options - What the word's sentence interpolates, when it has a word.
 * @returns The word, or the marked value.
 */
export function wordFor(
  t: TFunction,
  key: string,
  value: string,
  options: Record<string, string> = {},
): string {
  return i18next.exists(key) ? t(key, options) : markedText(value);
}
