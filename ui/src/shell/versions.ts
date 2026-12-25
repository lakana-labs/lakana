/**
 * The versions that ran a query or a task's attempt, in words.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";

/** What a query run and an attempt both say about what ran them. */
export interface RanVersions {
  /** The version of DuckDB; null when none ran or it was not recorded. */
  readonly engine_version: string | null;
  /** The version of Lakana; null when it was not recorded. */
  readonly lakana_version: string | null;
}

/**
 * Names the versions, or says that none was recorded: a missing version is never guessed.
 *
 * @param ran - The query run or the attempt.
 * @param t - The translation function.
 * @returns For example "DuckDB 2.0.1, Lakana 0.26.0", or null when neither is known.
 */
export function versionsText(ran: RanVersions, t: TFunction): string | null {
  const { engine_version: engine, lakana_version: lakana } = ran;
  if (engine !== null && lakana !== null) {
    return t("versions.both", { engine, lakana });
  }
  if (engine !== null) {
    return t("versions.engine", { engine });
  }
  return lakana === null ? null : t("versions.lakana", { lakana });
}
