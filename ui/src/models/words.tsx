/**
 * The words and pills of the Models area for the server's values: a pointer's name, a format, a
 * version that runs code when loaded, a drift state, an A/B test's state, how a pointer or a test
 * changed, and a share in basis points. Each of those lists is open: a value a newer server sends
 * that the interface has no word for is shown as sent, with the glyph of a state it does not know.
 *
 * @packageDocumentation
 */
import i18next, { type TFunction } from "i18next";
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import type { ModelDriftSummaryOut } from "../api/models";
import { wordFor } from "../i18n/serverWord";
import { StatusLabel } from "../status/StatusLabel";
import "./modelStrings";

/** The pointers with a word of their own: roles, so each is a quiet pill, never a tinted one. */
const POINTERS: ReadonlySet<string> = new Set(["champion", "challenger"]);

/**
 * A known value's quiet pill, or a value a newer server sends as `other`, named as sent.
 *
 * @param props - The value, its key and the values with a word.
 * @param props.value - The server's value.
 * @param props.prefix - The key its word sits under, such as `models.words.pointer`.
 * @param props.known - The values with a word.
 * @returns The pill.
 */
function NamedPill({
  value,
  prefix,
  known,
}: {
  readonly value: string;
  readonly prefix: string;
  readonly known: ReadonlySet<string>;
}): JSX.Element {
  const { t } = useTranslation();
  return known.has(value) ? (
    <span className="pill pill-neutral">{t(`${prefix}.${value}`)}</span>
  ) : (
    <StatusLabel kind="other" value={value} />
  );
}

/**
 * A pointer's name as a quiet pill (a role, not a state), any other name as sent.
 *
 * @param props - The pointer.
 * @param props.pointer - Its name.
 * @returns The pill.
 */
export function PointerPill({ pointer }: { readonly pointer: string }): JSX.Element {
  return <NamedPill value={pointer} prefix="models.words.pointer" known={POINTERS} />;
}

/** The A/B test states with a quiet pill of their own; Running has the running glyph. */
const QUIET_STATUSES: ReadonlySet<string> = new Set(["ended"]);

/**
 * An A/B test's state as a pill: Running with the running glyph, Ended quiet, any other state as
 * sent.
 *
 * @param props - The state.
 * @param props.status - The state as the server sent it.
 * @returns The pill.
 */
export function TestStatus({ status }: { readonly status: string }): JSX.Element {
  const { t } = useTranslation();
  if (status === "running") {
    return <StatusLabel kind="running" label={t("models.words.status.running")} />;
  }
  return <NamedPill value={status} prefix="models.words.status" known={QUIET_STATUSES} />;
}

/**
 * The warning that loading a version runs code it carries (a pickle).
 *
 * @returns The pill.
 */
export function RunsCodePill(): JSX.Element {
  const { t } = useTranslation();
  return <StatusLabel kind="warning" label={t("models.words.runsCode")} />;
}

/**
 * A drift state as a pill: Needs a look warns, Steady is well, a result not judged is quiet with
 * its reason, and a state a newer server sends is shown as sent.
 *
 * @param props - The state.
 * @param props.state - The state as the server sent it.
 * @returns The pill.
 */
export function DriftResultState({ state }: { readonly state: string }): JSX.Element {
  const { t } = useTranslation();
  switch (state) {
    case "fired":
      return <StatusLabel kind="warning" label={t("models.words.drift.fired")} />;
    case "ok":
      return <StatusLabel kind="succeeded" label={t("models.words.drift.ok")} />;
    case "no_history":
      return <span className="pill pill-neutral">{t("models.words.drift.no_history")}</span>;
    case "no_metrics":
      return <span className="pill pill-neutral">{t("models.words.drift.no_metrics")}</span>;
    default:
      return <StatusLabel kind="other" value={state} />;
  }
}

/**
 * How a model or a version drifts, as a pill: the state of its newest scoring run's results that
 * most needs a look, or No results yet for one without any.
 *
 * @param props - The summary.
 * @param props.summary - The newest scoring run's summary; null when no run has results.
 * @returns The pill.
 */
export function DriftState({
  summary,
}: {
  readonly summary: ModelDriftSummaryOut | null | undefined;
}): JSX.Element {
  const { t } = useTranslation();
  if (summary == null) {
    return <span className="pill pill-neutral">{t("models.words.drift.none")}</span>;
  }
  return <DriftResultState state={summary.state} />;
}

/**
 * A server value's word, or, for a value a newer server sends that has none, the value as sent
 * with the glyph of a state the interface does not know.
 *
 * @param props - The word's key and the value.
 * @param props.wordKey - The translation key of the value's word.
 * @param props.value - The value as the server sent it.
 * @returns The word, or the pill of an unknown value.
 */
function OpenWord({
  wordKey,
  value,
}: {
  readonly wordKey: string;
  readonly value: string;
}): JSX.Element {
  const { t } = useTranslation();
  return i18next.exists(wordKey) ? <>{t(wordKey)}</> : <StatusLabel kind="other" value={value} />;
}

/**
 * A model format in words: the library's own spelling, or the format as sent.
 *
 * @param props - The format.
 * @param props.format - The format as the server sent it.
 * @returns The word.
 */
export function FormatWord({ format }: { readonly format: string }): JSX.Element {
  return <OpenWord wordKey={`models.words.format.${format}`} value={format} />;
}

/**
 * A drift result's kind in words (Feature, Prediction), or the kind as sent.
 *
 * @param t - The translation function.
 * @param kind - The kind.
 * @returns The word, as text for a menu's choice.
 */
export function driftKindWord(t: TFunction, kind: string): string {
  return wordFor(t, `models.words.driftKind.${kind}`, kind);
}

/**
 * A drift result's kind in words (Feature, Prediction), or the kind as sent.
 *
 * @param props - The kind.
 * @param props.kind - The kind as the server sent it.
 * @returns The word.
 */
export function DriftKindWord({ kind }: { readonly kind: string }): JSX.Element {
  return <OpenWord wordKey={`models.words.driftKind.${kind}`} value={kind} />;
}

/**
 * The measure a drift result judged, in words (PSI, Empty share), or the measure as sent.
 *
 * @param props - The measure.
 * @param props.measure - The measure as the server sent it.
 * @returns The word.
 */
export function MeasureWord({ measure }: { readonly measure: string }): JSX.Element {
  return <OpenWord wordKey={`models.words.measure.${measure}`} value={measure} />;
}

/**
 * What a drift result was compared with, in words, or the reference as sent.
 *
 * @param props - The reference.
 * @param props.reference - `training`, `first_run` or `previous`, as the server sent it.
 * @returns The words.
 */
export function ReferenceWord({ reference }: { readonly reference: string }): JSX.Element {
  return <OpenWord wordKey={`models.words.reference.${reference}`} value={reference} />;
}

/**
 * A share of entities in basis points as a percentage, with up to two decimals.
 *
 * @param t - The translation function.
 * @param basisPoints - The share; `1000` is 10 %.
 * @returns The text, such as `10 %` or `1.25 %`.
 */
export function shareText(t: TFunction, basisPoints: number): string {
  return t("models.words.share", { share: basisPoints / 100 });
}

/**
 * How a pointer or a test changed, in words; a change a newer server sends, as sent with the
 * glyph of a state the interface does not know.
 *
 * @param props - The change and its kind.
 * @param props.change - The change as the server sent it.
 * @param props.of - Whether it is a pointer's or a test's.
 * @returns The word, or the pill of an unknown change.
 */
export function ChangeWord({
  change,
  of,
}: {
  readonly change: string;
  readonly of: "pointer" | "test";
}): JSX.Element {
  const { t } = useTranslation();
  const key = `models.words.${of === "pointer" ? "pointerChange" : "testChange"}.${change}`;
  return i18next.exists(key) ? <>{t(key)}</> : <StatusLabel kind="other" value={change} />;
}
