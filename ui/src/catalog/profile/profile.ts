/**
 * The figures of a column's profile as a person reads them: the deciles of its percentiles, the
 * share of each common value, and a value written for its kind.
 *
 * @packageDocumentation
 */
import type { TopValueOut } from "../../api/profiles";

/** A common value with its count and its share of the sampled non-null rows. */
interface Share {
  /** The value as text. */
  readonly value: string;
  /** Its rows in the sample. */
  readonly count: number;
  /** Its share, 0 to 1. */
  readonly share: number;
}

/** The common values' shares, and that of the rest. */
export interface Shares {
  /** Each common value, as the server ordered them. */
  readonly values: readonly Share[];
  /** The rows outside them with their share; null when the server sent no count of them. */
  readonly other: { readonly count: number; readonly share: number } | null;
}

/** The deciles a profile shows: p0, p10 … p100. */
const DECILES = 11;

/** Milliseconds in a day. */
const DAY = 86_400_000;

/**
 * The deciles of a column's percentiles: p0, p10 … p100 of the 101 the server keeps. A list of
 * another length gives the nearest of its own.
 *
 * @param quantiles - The percentiles, lowest first.
 * @returns Eleven values, or none for no percentiles.
 */
export function deciles(quantiles: readonly number[]): readonly number[] {
  if (quantiles.length === 0) {
    return [];
  }
  const last = quantiles.length - 1;
  return Array.from(
    { length: DECILES },
    (_, index) => quantiles[Math.round((index * last) / (DECILES - 1))] as number,
  );
}

/**
 * Each common value's share of the sampled non-null rows (the common values and `other`
 * together), and the share of the rest.
 *
 * @param top - The common values with their counts.
 * @param other - The sampled non-null rows outside them; null when not sent.
 * @returns The shares; all 0 when no row was sampled.
 */
export function shares(top: readonly TopValueOut[], other: number | null): Shares {
  const total = top.reduce((sum, value) => sum + value.count, other ?? 0);
  const of = (count: number): number => (total === 0 ? 0 : count / total);
  return {
    values: top.map((value) => ({
      value: value.value,
      count: value.count,
      share: of(value.count),
    })),
    other: other === null ? null : { count: other, share: of(other) },
  };
}

/**
 * A number written for the language: a whole one with every digit, one of 1 or more with up to
 * two places, a smaller one with three significant digits.
 *
 * @param value - The number.
 * @param language - The person's language.
 * @returns The text.
 */
function numberText(value: number, language: string): string {
  const options: Intl.NumberFormatOptions = Number.isInteger(value)
    ? {}
    : Math.abs(value) >= 1
      ? { maximumFractionDigits: 2 }
      : { maximumSignificantDigits: 3 };
  return new Intl.NumberFormat(language, options).format(value);
}

/**
 * A profile's value written for its kind: a date (days since 1970-01-01) as a date, a timestamp
 * (microseconds UTC) as the person's local time with its zone, anything else as a number. A date
 * or time outside the years 1 to 9999 shows as the number.
 *
 * @param kind - The column's profile kind, as the server sent it.
 * @param value - The value.
 * @param language - The person's language.
 * @param timeZone - The zone a timestamp is written in; the person's own when not given.
 * @returns The text.
 */
export function profileValue(
  kind: string,
  value: number,
  language: string,
  timeZone?: string,
): string {
  const ms =
    kind === "date"
      ? Math.trunc(value) * DAY
      : kind === "timestamp"
        ? Math.floor(value / 1_000)
        : null;
  const year = ms === null ? Number.NaN : new Date(ms).getUTCFullYear();
  if (ms === null || !(year >= 1 && year <= 9_999)) {
    return numberText(value, language);
  }
  return new Intl.DateTimeFormat(
    language,
    kind === "date"
      ? { dateStyle: "medium", timeZone: "UTC" }
      : {
          year: "numeric",
          month: "short",
          day: "numeric",
          hour: "numeric",
          minute: "2-digit",
          timeZoneName: "short",
          timeZone,
        },
  ).format(ms);
}
