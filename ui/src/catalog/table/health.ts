/**
 * What the Overview says about a table's health, in sentences. The server's own words and kinds
 * are used as they are; where it gives no sentence there is one neutral sentence per kind, which
 * claims no direction: a rise or a drop is never worked out here.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";

import type { TableHealthOut } from "../../api";
import "./tableStrings";
import type { MessageKey } from "../../i18n/messageKey";

/** One line of the health block. */
export interface FiredLine {
  /** Whether a signal or a check produced it. */
  readonly kind: "signal" | "check";
  /** `failing` for what blocks or fails, `warning` for the rest. */
  readonly severity: "failing" | "warning";
  /** The sentence. */
  readonly sentence: string;
}

type Check = TableHealthOut["checks"][number];
type Signal = TableHealthOut["signals"][number];

const SIGNALS = ["freshness", "volume", "null_rate", "range", "schema", "drift"];

/**
 * The neutral sentence for a signal's kind.
 *
 * @param signal - The signal.
 * @param t - The translation function.
 * @returns The sentence.
 */
function neutral(signal: Signal, t: TFunction): string {
  return SIGNALS.includes(signal.signal)
    ? t(`table.healthBlock.signal.${signal.signal}`, { column: signal.column ?? "" })
    : t("table.healthBlock.signal.unknown", { signal: signal.signal });
}

/**
 * The sentence of a fired signal: the server's alert, unless its values are hidden from the
 * reader or it gave none.
 *
 * @param signal - The signal.
 * @param t - The translation function.
 * @returns The sentence.
 */
function signalSentence(signal: Signal, t: TFunction): string {
  if (signal.values_hidden) {
    return `${neutral(signal, t)} ${t("table.healthBlock.valuesHidden")}`;
  }
  return signal.alert ?? neutral(signal, t);
}

/**
 * The sentence of a check that did not pass: its name, how many rows broke it when that is
 * known, and for a failed one what happened to the table.
 *
 * @param check - The check's newest result.
 * @param t - The translation function.
 * @returns The sentence.
 */
function checkSentence(check: Check, t: TFunction): string {
  const words = { name: check.name, count: check.failing_rows ?? 0 };
  if (check.outcome === "errored") {
    return check.error === null
      ? t("table.healthBlock.erroredPlain", words)
      : t("table.healthBlock.errored", { ...words, error: check.error });
  }
  const verb = check.outcome === "failed" ? "failed" : "warned";
  const found =
    check.failing_rows === null
      ? t(`table.healthBlock.${verb}Uncounted`, words)
      : t(`table.healthBlock.${verb}`, words);
  const back =
    check.outcome === "failed" &&
    (check.rollback_outcome === "rolled_back" || check.rollback_outcome === "unpublished")
      ? t(`table.healthBlock.${check.rollback_outcome}`)
      : null;
  return back === null ? found : `${found} ${back}`;
}

/**
 * The lines that say what is wrong: each check that did not pass and each signal that fired,
 * blocking signals first, then failed and errored checks, the other signals, and warned checks.
 *
 * @param health - The health the server answered.
 * @param t - The translation function.
 * @returns The lines, worst first.
 */
export function firedLines(health: TableHealthOut, t: TFunction): readonly FiredLine[] {
  const fired = health.signals.filter((signal) => signal.state === "fired");
  const signalLine = (signal: Signal, severity: FiredLine["severity"]): FiredLine => ({
    kind: "signal",
    severity,
    sentence: signalSentence(signal, t),
  });
  const checkLine = (check: Check, severity: FiredLine["severity"]): FiredLine => ({
    kind: "check",
    severity,
    sentence: checkSentence(check, t),
  });
  const of = (outcome: string): Check[] =>
    health.checks.filter((check) => check.outcome === outcome);
  return [
    ...fired.filter((signal) => signal.effect === "block").map((s) => signalLine(s, "failing")),
    ...of("failed").map((check) => checkLine(check, "failing")),
    ...of("errored").map((check) => checkLine(check, "failing")),
    ...fired.filter((signal) => signal.effect !== "block").map((s) => signalLine(s, "warning")),
    ...of("warned").map((check) => checkLine(check, "warning")),
  ];
}

/**
 * Whether the table has been judged at all: it has a check, a check the reader may not see, or a
 * signal with a verdict.
 *
 * @param health - The health the server answered.
 * @returns False for a table with no checks and no signal that could judge it.
 */
export function judged(health: TableHealthOut): boolean {
  return (
    health.checks.length > 0 ||
    health.hidden_checks > 0 ||
    health.signals.some((signal) => signal.state === "ok" || signal.state === "fired")
  );
}

/**
 * A value as a finite number, or null for anything else.
 *
 * @param value - The value.
 * @returns The number, or null.
 */
function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** The words of the observed values and bands, under the Health tab's strings. */
const SIGNAL_WORDS = "table.healthTab.signals";

/**
 * A length of time in the plainest unit, rounded down like the server's `_duration`: minutes
 * under two hours, hours under two days, else days.
 *
 * @param seconds - The time.
 * @param t - The translation function.
 * @param number - The person's number format.
 * @returns The words, such as "54 minutes".
 */
function duration(seconds: number, t: TFunction, number: Intl.NumberFormat): string {
  const whole = Math.max(Math.floor(seconds), 0);
  const [count, unit]: [number, "minutes" | "hours" | "days"] =
    whole < 7_200
      ? [Math.floor(whole / 60), "minutes"]
      : whole < 172_800
        ? [Math.floor(whole / 3_600), "hours"]
        : [Math.floor(whole / 86_400), "days"];
  return t(`${SIGNAL_WORDS}.duration.${unit}`, { count, shown: number.format(count) });
}

/**
 * A share as a percentage, clipped to 0 to 100 % and with one decimal, like the server's
 * `_percent`.
 *
 * @param share - The share, 0 to 1.
 * @param language - The person's language.
 * @returns The number, without the sign.
 */
function percent(share: number, language: string): string {
  return new Intl.NumberFormat(language, {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }).format(Math.min(Math.max(share, 0), 1) * 100);
}

/**
 * A row count, rounded and never below zero, like the server's `_count`.
 *
 * @param value - The count.
 * @param number - The person's number format.
 * @returns The count.
 */
function rows(value: number, number: Intl.NumberFormat): string {
  return number.format(Math.round(Math.max(value, 0)));
}

/**
 * A number exactly as Python's `,.6g` writes it in the server's sentences: six significant
 * digits without trailing zeros, the exponent form (`2.14748e+09`, two exponent digits at least)
 * when the rounded exponent is below -4 or 6 and above, else grouped digits.
 *
 * @param value - The number.
 * @param language - The person's language, for the grouped digits.
 * @returns The text.
 */
function general(value: number, language: string): string {
  // `toExponential` always writes a mantissa and an exponent.
  const [mantissa, power] = value.toExponential(5).split("e") as [string, string];
  const exponent = Number(power);
  if (value !== 0 && (exponent < -4 || exponent >= 6)) {
    const digits = mantissa.replace(/\.?0+$/, "");
    const sign = exponent < 0 ? "-" : "+";
    return `${digits}e${sign}${String(Math.abs(exponent)).padStart(2, "0")}`;
  }
  return new Intl.NumberFormat(language, { maximumSignificantDigits: 6 }).format(value);
}

/**
 * A range bound as the person reads it, like the server's `_bound_text`: an integer whole, a date
 * for days since 1970 and a time in UTC for microseconds since 1970, in words in the person's
 * language, else six significant digits. A date or time out of the range a browser can show (an
 * `infinity` timestamp, say) falls back to the number, as on the server.
 *
 * @param kind - The range's kind: `integer`, `number`, `date` or `timestamp`.
 * @param value - The bound.
 * @param language - The person's language.
 * @returns The text.
 */
function bound(kind: unknown, value: number, language: string): string {
  if (kind === "integer") {
    return new Intl.NumberFormat(language).format(Math.trunc(value));
  }
  // Days are whole, as Python's timedelta(days=int(value)) takes them.
  const ms =
    kind === "date"
      ? Math.trunc(value) * 86_400_000
      : kind === "timestamp"
        ? Math.floor(value / 1_000)
        : null;
  // Python's dates and times hold years 1 to 9999; outside, the server writes the number.
  const year = ms === null ? Number.NaN : new Date(ms).getUTCFullYear();
  if (ms !== null && year >= 1 && year <= 9_999) {
    const time = new Intl.DateTimeFormat(
      language,
      kind === "date"
        ? { dateStyle: "medium", timeZone: "UTC" }
        : { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" },
    ).format(ms);
    return kind === "date" ? time : `${time} UTC`;
  }
  return general(value, language);
}

/**
 * An observed value or a band as `key value` pairs, each value as the server sent it, leaving
 * out the absent ones: for a signal or shape the interface has no words for.
 *
 * @param values - The object.
 * @param t - The translation function.
 * @returns The pairs, or "None" when every value is absent.
 */
function valuePairs(values: Readonly<Record<string, unknown>>, t: TFunction): string {
  const shown = Object.entries(values)
    .filter(([, value]) => value !== null && value !== undefined)
    .map(([key, value]) => `${key} ${typeof value === "string" ? value : JSON.stringify(value)}`);
  return shown.length === 0 ? t(`${SIGNAL_WORDS}.nothing`) : shown.join(", ");
}

/**
 * Words for one cell that can never break the page: a formatter that throws (a value no browser
 * can format) gives the server's pairs instead, for that cell alone.
 *
 * @param words - Makes the words.
 * @param values - The values, for the pairs.
 * @param t - The translation function.
 * @returns The words, or the pairs.
 */
function safely(
  words: () => string,
  values: Readonly<Record<string, unknown>>,
  t: TFunction,
): string {
  try {
    return words();
  } catch {
    return valuePairs(values, t);
  }
}

/**
 * Every reason the server records instead of values (`{"reason": …}` in lakana-core's health
 * signals and drift; `SIGNAL_REASONS` in the server's schemas).
 */
const REASONS: ReadonlySet<string> = new Set([
  "error",
  "no_rows",
  "not_finite",
  "not_recorded",
  "paused",
  "reference_gone",
  "retyped",
  "too_few_rows",
  "unreadable",
]);

/**
 * The words for a reason the server records instead of values.
 *
 * @param reason - The reason.
 * @param t - The translation function.
 * @returns The words, or null for a reason the server never sends.
 */
export function reasonWord(reason: string, t: TFunction): string | null {
  return REASONS.has(reason) ? t(`${SIGNAL_WORDS}.reasons.${reason}`) : null;
}

/** The shift of the null share from which drift fires when the band gives none (`NULL_RATE_SHIFT`). */
const NULL_RATE_SHIFT = 0.1;

/**
 * The values of a drift signal's column in words, like the server's alert: the PSI when it was
 * judged on the values, the median of a number, date or time, or the most common value of a text
 * with its share, else the share of empty values. A band says the rule that fires: the PSI, or
 * for a column judged on its empty values alone the shift in points.
 *
 * @param values - The signal's `observed` or `band`.
 * @param threshold - The band's PSI from which it fires; null for `observed`.
 * @param t - The translation function.
 * @param language - The person's language.
 * @param nullsOnly - Whether the column was judged on its share of empty values alone.
 * @returns The words, or the server's pairs when none of them is there.
 */
function driftText(
  values: Readonly<Record<string, unknown>>,
  threshold: number | null,
  t: TFunction,
  language: string,
  nullsOnly = false,
): string {
  const twoPlaces = new Intl.NumberFormat(language, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const psi = finite(values["psi"]);
  const median = finite(values["median"]);
  const share = finite(values["share"]);
  const top = values["top"];
  const nullRate = finite(values["null_rate"]);
  const parts: string[] = [];
  if (threshold !== null && nullsOnly) {
    const shift = finite(values["null_rate_shift"]) ?? NULL_RATE_SHIFT;
    parts.push(
      t("table.healthTab.signals.driftWords.points", { points: percent(shift, language) }),
    );
  } else if (threshold !== null) {
    parts.push(
      t("table.healthTab.signals.driftWords.threshold", { threshold: twoPlaces.format(threshold) }),
    );
  } else if (psi !== null) {
    parts.push(t("table.healthTab.signals.driftWords.psi", { psi: twoPlaces.format(psi) }));
  }
  if (median !== null) {
    parts.push(
      t("table.healthTab.signals.driftWords.median", {
        median: bound(values["kind"], median, language),
      }),
    );
  } else if (typeof top === "string" && share !== null) {
    parts.push(
      t("table.healthTab.signals.driftWords.top", { value: top, share: percent(share, language) }),
    );
  } else if (nullRate !== null) {
    parts.push(
      t("table.healthTab.signals.driftWords.empty", { share: percent(nullRate, language) }),
    );
  }
  const judged = threshold === null ? parts.length > 0 : parts.length > 1;
  return judged ? parts.join(", ") : valuePairs(values, t);
}

/**
 * What a signal observed, in words, without a guard.
 *
 * @param signal - The signal's kind.
 * @param observed - What it observed.
 * @param t - The translation function.
 * @param language - The person's language.
 * @returns The words.
 */
function observedText(
  signal: string,
  observed: Readonly<Record<string, unknown>>,
  t: TFunction,
  language: string,
): string {
  const number = new Intl.NumberFormat(language);
  const words = `${SIGNAL_WORDS}.observedWords`;
  const reason = observed["reason"];
  const known = typeof reason === "string" ? reasonWord(reason, t) : null;
  if (known !== null) {
    return known;
  }
  if (signal === "freshness") {
    const seconds = finite(observed["seconds"]);
    if (seconds !== null) {
      return t(`${words}.freshness`, { duration: duration(seconds, t, number) });
    }
  }
  if (signal === "volume") {
    const added = finite(observed["added"]);
    const total = finite(observed["total"]);
    if (added !== null) {
      const first =
        observed["loaded"] === false
          ? t(`${words}.nothingLoaded`)
          : t(`${words}.rowsAdded`, { count: added, added: rows(added, number) });
      return total === null
        ? first
        : t(`${words}.withTotal`, { first, total: rows(total, number) });
    }
  }
  if (signal === "null_rate") {
    const nulls = finite(observed["nulls"]);
    const values = finite(observed["values"]);
    if (nulls !== null && values !== null) {
      return t(`${words}.nullRate`, {
        count: values,
        nulls: number.format(nulls),
        values: number.format(values),
      });
    }
  }
  if (signal === "range") {
    const lower = finite(observed["lower"]);
    const upper = finite(observed["upper"]);
    if (lower !== null && upper !== null) {
      const kind = observed["kind"];
      return t(`${words}.range`, {
        lower: bound(kind, lower, language),
        upper: bound(kind, upper, language),
      });
    }
  }
  if (signal === "drift") {
    return driftText(observed, null, t, language);
  }
  if (signal === "schema" && Array.isArray(observed["columns"])) {
    const columns = t(`${words}.columns`, {
      count: observed["columns"].length,
      shown: number.format(observed["columns"].length),
    });
    const changes = (["added", "dropped", "retyped"] as const)
      .map((change) => {
        const list = observed[change];
        return Array.isArray(list) && list.length > 0
          ? t(`${words}.${change}`, { count: list.length, shown: number.format(list.length) })
          : null;
      })
      .filter((change) => change !== null);
    return changes.length === 0 ? columns : `${columns}: ${changes.join(", ")}`;
  }
  return valuePairs(observed, t);
}

/**
 * What a signal observed, in words, mirroring the server's sentences: freshness as the time
 * since the last write, volume as the rows added (or nothing loaded) and in total, empty values
 * as how many of how many, a range from its lowest to its highest value, the columns by how many
 * there are and what changed, and a reason recorded instead of values in words. Any other signal
 * or shape reads as the server's pairs without the absent ones; "null" is never shown, and a
 * value no browser can format falls back to the pairs.
 *
 * @param signal - The signal's kind.
 * @param observed - What it observed.
 * @param t - The translation function.
 * @param language - The person's language, for numbers and dates.
 * @returns The words.
 */
export function observedWords(
  signal: string,
  observed: Readonly<Record<string, unknown>>,
  t: TFunction,
  language: string,
): string {
  return safely(() => observedText(signal, observed, t, language), observed, t);
}

/**
 * The days a weekday's volume band can be of, by the names the server stores
 * (`WEEKDAYS` in lakana-core's health_signals.py, #637).
 */
const WEEKDAYS = [
  "monday",
  "tuesday",
  "wednesday",
  "thursday",
  "friday",
  "saturday",
  "sunday",
] as const;

/**
 * The words for the day a volume band is of: its weekday when its basis is one, else null (a
 * band of all days, one recorded before #637, or a day name this interface does not know).
 *
 * @param band - The usual band.
 * @returns The translation key of the day's words, or null.
 */
function bandWeekday(band: Readonly<Record<string, unknown>>): MessageKey | null {
  const day = WEEKDAYS.find((one) => band["basis"] === "weekday" && one === band["weekday"]);
  return day === undefined ? null : `${SIGNAL_WORDS}.bandWords.weekdays.${day}`;
}

/**
 * A signal's usual band in words, without a guard.
 *
 * @param signal - The signal's kind.
 * @param band - The usual band.
 * @param observed - What the signal observed, for a range's kind; null when unknown.
 * @param t - The translation function.
 * @param language - The person's language.
 * @returns The words.
 */
function bandText(
  signal: string,
  band: Readonly<Record<string, unknown>>,
  observed: Readonly<Record<string, unknown>> | null,
  t: TFunction,
  language: string,
): string {
  const number = new Intl.NumberFormat(language);
  const words = `${SIGNAL_WORDS}.bandWords`;
  const low = finite(band["low"]);
  const high = finite(band["high"]);
  if (signal === "freshness" && high !== null) {
    return t(`${words}.freshness`, { duration: duration(high, t, number) });
  }
  if (signal === "drift") {
    const threshold = finite(band["threshold"]);
    if (threshold !== null) {
      const nullsOnly = observed !== null && finite(observed["psi"]) === null;
      return driftText(band, threshold, t, language, nullsOnly);
    }
  }
  if (signal === "range") {
    // The server's sentence says the usual values from min to max; the band's low and high add
    // its tolerance.
    const lower = finite(band["min"]) ?? low;
    const upper = finite(band["max"]) ?? high;
    if (lower !== null && upper !== null) {
      const kind = observed?.["kind"];
      return t(`${SIGNAL_WORDS}.observedWords.range`, {
        lower: bound(kind, lower, language),
        upper: bound(kind, upper, language),
      });
    }
  }
  if (low !== null && high !== null) {
    if (signal === "volume") {
      const counts = {
        count: Math.round(Math.max(high, 0)),
        low: rows(low, number),
        high: rows(high, number),
      };
      const weekday = bandWeekday(band);
      return weekday === null
        ? t(`${words}.volume`, counts)
        : t(`${words}.volumeOn`, { ...counts, weekday: t(weekday) });
    }
    if (signal === "null_rate") {
      return low <= 0
        ? t(`${words}.nullRateUpTo`, { high: percent(high, language) })
        : t(`${words}.nullRate`, { low: percent(low, language), high: percent(high, language) });
    }
  }
  return valuePairs(band, t);
}

/**
 * A signal's usual band in words, matching {@link observedWords} and the server's sentences:
 * freshness as the longest time between writes, volume as the rows usually added (rounded, never
 * below zero; on the band's weekday when it is a weekday's band), empty values as their usual share (clipped to 0 to 100 %), and a range from its
 * usual lowest to highest value in the column's own kind. Any other signal or shape reads as the
 * server's pairs without the absent ones, and a value no browser can format falls back to them.
 *
 * @param signal - The signal's kind.
 * @param band - The usual band.
 * @param observed - What the signal observed, for a range's kind; null when unknown.
 * @param t - The translation function.
 * @param language - The person's language, for numbers and dates.
 * @returns The words.
 */
export function bandWords(
  signal: string,
  band: Readonly<Record<string, unknown>>,
  observed: Readonly<Record<string, unknown>> | null,
  t: TFunction,
  language: string,
): string {
  return safely(() => bandText(signal, band, observed, t, language), band, t);
}

/** The word for each effect the server sends (`EFFECTS` in lakana-core's health_signals.py). */
const EFFECT_WORDS: Readonly<Record<string, string>> = {
  warn: `${SIGNAL_WORDS}.effects.warn`,
  block: `${SIGNAL_WORDS}.effects.block`,
  off: `${SIGNAL_WORDS}.effects.off`,
};

/**
 * The word for a signal's effect.
 *
 * @param effect - The effect the server sent.
 * @param t - The translation function.
 * @returns The word, or null for a value the server never sends.
 */
export function effectWord(effect: string, t: TFunction): string | null {
  return Object.hasOwn(EFFECT_WORDS, effect) ? t(EFFECT_WORDS[effect] ?? "") : null;
}
