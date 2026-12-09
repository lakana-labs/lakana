/**
 * The word for what started a run.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";

import { wordFor } from "../i18n/serverWord";

/**
 * The word for what started a run (`schedule`, `api`, `manual`, `deploy`, or `none` for a run
 * of no job); a trigger a newer server sends is its code, hidden characters marked.
 *
 * @param t - The translation function.
 * @param trigger - The trigger.
 * @returns The word.
 */
export function triggerWord(t: TFunction, trigger: string): string {
  return wordFor(t, `jobs.trigger.${trigger}`, trigger);
}
