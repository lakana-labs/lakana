/**
 * Whether the SQL of a project version's asset or check can be shown, and why not, in words: the
 * list's SQL column and the source's dialog say it the same way.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import type { ContentReason, VersionAssetOut, VersionCheckOut } from "../api/projectVersions";
import { VisibleText } from "../shell/VisibleText";
import "./projectVersionStrings";

/** An asset or a check of a project version. */
export type VersionEntry = VersionAssetOut | VersionCheckOut;

/** The reasons this interface words itself; a newer one is said in the server's words. */
const KNOWN_REASONS: readonly string[] = [
  "restricted",
  "not_recorded",
  "not_scanned",
  "scan_incomplete",
] satisfies readonly ContentReason[];

/**
 * Whether the entry's SQL can be shown: no reason withholds it and it reads no table the reader
 * may not read.
 *
 * @param entry - The asset or check.
 * @returns True when opening it shows its SQL.
 */
export function sqlShown(entry: VersionEntry): boolean {
  return entry.content_reason === null && entry.hidden_references === 0;
}

/**
 * Whether the words for why the entry's SQL is withheld are this interface's own, so that the
 * server's sentence (what to do) may follow them without saying the same thing twice.
 *
 * @param entry - The asset or check.
 * @returns True for a reason this interface words.
 */
export function ownWords(entry: VersionEntry): boolean {
  return entry.hidden_references > 0 || KNOWN_REASONS.includes(entry.content_reason ?? "");
}

/**
 * A reason a newer server sends: its own sentence, or without one, that the SQL is not shown for
 * a reason this interface does not know, the code after it.
 *
 * @param props - The reason and its sentence.
 * @param props.reason - The reason's code.
 * @param props.message - The server's sentence, or null.
 * @returns The words.
 */
function UnknownReason({
  reason,
  message,
}: {
  readonly reason: string;
  readonly message: string | null;
}): JSX.Element {
  const { t } = useTranslation();
  return message === null ? (
    <>{t("jobs.version.sql.unknownReason", { reason })}</>
  ) : (
    <VisibleText text={message} />
  );
}

/** Properties of {@link SqlWords}. */
export interface SqlWordsProps {
  /** The asset or check. */
  readonly entry: VersionEntry;
}

/**
 * Says whether the entry's SQL is shown (and how many values that look like credentials it
 * hides), or why not: the tables it reads that the reader may not read, a reason in this
 * interface's words, or a newer server's reason in its own sentence.
 *
 * @param props - The entry.
 * @param props.entry - The asset or check.
 * @returns The words.
 */
export function SqlWords({ entry }: SqlWordsProps): JSX.Element {
  const { t } = useTranslation();
  if (entry.hidden_references > 0) {
    return <>{t("jobs.version.sql.hiddenReferences", { count: entry.hidden_references })}</>;
  }
  if (entry.content_reason !== null) {
    return KNOWN_REASONS.includes(entry.content_reason) ? (
      <>{t(`jobs.version.sql.reasons.${entry.content_reason}`)}</>
    ) : (
      <UnknownReason reason={entry.content_reason} message={entry.content_message} />
    );
  }
  return (
    <>
      {entry.hidden_credentials > 0
        ? t("jobs.version.sql.shownHidden", { count: entry.hidden_credentials })
        : t("jobs.version.sql.shown")}
    </>
  );
}
