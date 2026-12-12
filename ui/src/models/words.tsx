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

/** The pointers with a word of their own, and the tint of each pill. */
const POINTER_TONES: Readonly<Record<string, "accent" | "neutral">> = {
  champion: "accent",
  challenger: "neutral",
};

/** The A/B test states with a word of their own, and the tint of each pill. */
const STATUS_TONES: Readonly<Record<string, "accent" | "neutral">> = {
  running: "accent",
  ended: "neutral",
};

/**
 * A known value's pill, or a value a newer server sends as `other`, named as sent.
 *
 * @param props - The value, its key and the tints.
 * @param props.value - The server's value.
 * @param props.prefix - The key its word sits under, such as `models.words.status`.
 * @param props.tones - The tint of each value with a word.
 * @returns The pill.
 */
function NamedPill({
  value,
  prefix,
  tones,
}: {
  readonly value: string;
  readonly prefix: string;
  readonly tones: Readonly<Record<string, "accent" | "neutral">>;
}): JSX.Element {
  const { t } = useTranslation();
  const tone = Object.hasOwn(tones, value) ? tones[value] : undefined;
  return tone === undefined ? (
    <StatusLabel kind="other" value={value} />
  ) : (
    <span className={`pill pill-${tone}`}>{t(`${prefix}.${value}`)}</span>
  );
}

/**
 * A pointer's name as a pill: the champion in the accent, the challenger quiet, any other name
 * as sent.
 *
 * @param props - The pointer.
 * @param props.pointer - Its name.
 * @returns The pill.
 */
export function PointerPill({ pointer }: { readonly pointer: string }): JSX.Element {
  return <NamedPill value={pointer} prefix="models.words.pointer" tones={POINTER_TONES} />;
}

/**
 * An A/B test's state as a pill: Running in the accent (still, as no run moves it), Ended
 * quiet, any other state as sent.
 *
 * @param props - The state.
 * @param props.status - The state as the server sent it.
 * @returns The pill.
 */
export function TestStatus({ status }: { readonly status: string }): JSX.Element {
  return <NamedPill value={status} prefix="models.words.status" tones={STATUS_TONES} />;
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
 * How a model or a version drifts, as a pill: Needs a look warns, Steady is well, a run not
 * judged is quiet with its reason, and a model never scored says so. A state a newer server
 * sends is shown as sent.
 *
 * @param props - The summary.
 * @param props.summary - The newest scoring run's summary; null when none was scored.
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
  switch (summary.state as string) {
    case "fired":
      return <StatusLabel kind="warning" label={t("models.words.drift.fired")} />;
    case "ok":
      return <StatusLabel kind="succeeded" label={t("models.words.drift.ok")} />;
    case "no_history":
      return <span className="pill pill-neutral">{t("models.words.drift.no_history")}</span>;
    case "no_metrics":
      return <span className="pill pill-neutral">{t("models.words.drift.no_metrics")}</span>;
    default:
      return <StatusLabel kind="other" value={summary.state} />;
  }
}

/**
 * A model format in words: the library's own spelling, or the format as sent.
 *
 * @param t - The translation function.
 * @param format - The format.
 * @returns The word.
 */
export function formatWord(t: TFunction, format: string): string {
  return wordFor(t, `models.words.format.${format}`, format);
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
