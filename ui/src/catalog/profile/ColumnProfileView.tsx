/**
 * One column's profile, in numbers: what kind of values it holds, its rows, empty rows and
 * distinct values, and its values as far as the reader may see them: the mean and deciles of a
 * number, date or timestamp, or the most common values of a category with their shares. A
 * table's Health tab shows it for a drift signal's column, and a model version's training data
 * for each feature.
 *
 * @remarks
 * It shows only what the server sent, and less where the server says to: a column a policy
 * restricted when it was profiled (`counts_only`) and one a mask or row filter hides from the
 * reader (`values_hidden`) show their counts and say why, never a value. A kind the interface
 * does not know shows its counts and the kind as sent.
 * @packageDocumentation
 */
import type { JSX, ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { ColumnProfileOut, TopValueOut } from "../../api/profiles";
import { VisibleText } from "../../shell/VisibleText";
import { wordFor } from "../../i18n/serverWord";
import { deciles, profileValue, shares } from "./profile";
import "./profileStrings";

/** The profile kinds the interface has words for and knows how to write. */
const KINDS = ["number", "date", "timestamp", "category", "other"];

/** The strings of the view. */
const P = "columnProfile";

/** Properties of {@link ColumnProfileView}. */
export interface ColumnProfileViewProps {
  /** The column's profile, as the caller may see it. */
  readonly column: ColumnProfileOut;
  /** The rows its values come from; null when every row was read. */
  readonly sampled: number | null;
}

/**
 * The deciles of a number, date or timestamp column: p0, p10 … p100, each written for its kind.
 *
 * @param props - The column.
 * @param props.kind - Its profile kind.
 * @param props.quantiles - Its 101 percentiles.
 * @returns The table.
 */
function Deciles({
  kind,
  quantiles,
}: {
  readonly kind: string;
  readonly quantiles: readonly number[];
}): JSX.Element {
  const { t, i18n } = useTranslation();
  return (
    <table className="list list-static profile-table" aria-label={t(`${P}.deciles`)}>
      <thead>
        <tr>
          <th scope="col">{t(`${P}.percentile`)}</th>
          <th scope="col" className="number">
            {t(`${P}.value`)}
          </th>
        </tr>
      </thead>
      <tbody>
        {deciles(quantiles).map((value, index) => (
          <tr key={String(index)}>
            <th scope="row">{t(`${P}.percentileName`, { n: index * 10 })}</th>
            <td className="number">{profileValue(kind, value, i18n.language)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/**
 * The most common values of a column with their rows and shares, and the rest as Other.
 *
 * @param props - The column.
 * @param props.top - Its most common values.
 * @param props.other - The sampled rows outside them; null when not sent.
 * @returns The table.
 */
function Common({
  top,
  other,
}: {
  readonly top: readonly TopValueOut[];
  readonly other: number | null;
}): JSX.Element {
  const { t, i18n } = useTranslation();
  const count = new Intl.NumberFormat(i18n.language);
  const split = shares(top, other);
  const row = (key: string, name: ReactNode, rows: number, share: number): JSX.Element => (
    <tr key={key}>
      <td>{name}</td>
      <td className="number">{count.format(rows)}</td>
      <td className="number">{t(`${P}.shareValue`, { share: share * 100 })}</td>
    </tr>
  );
  return (
    <table className="list list-static profile-table" aria-label={t(`${P}.common`)}>
      <thead>
        <tr>
          <th scope="col">{t(`${P}.value`)}</th>
          <th scope="col" className="number">
            {t(`${P}.count`)}
          </th>
          <th scope="col" className="number">
            {t(`${P}.share`)}
          </th>
        </tr>
      </thead>
      <tbody>
        {split.values.map((value, index) =>
          row(
            String(index),
            <VisibleText text={value.value} breakable />,
            value.count,
            value.share,
          ),
        )}
        {split.other !== null &&
          row("other", t(`${P}.other`), split.other.count, split.other.share)}
      </tbody>
    </table>
  );
}

/**
 * The column's profile: its facts, a line on where its values come from, and its values as
 * tables, or the words that say why none are shown.
 *
 * @param props - The column and its sample.
 * @param props.column - The column's profile.
 * @param props.sampled - The rows its values come from; null when every row was read.
 * @returns The view.
 */
export function ColumnProfileView({ column, sampled }: ColumnProfileViewProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const hidden = column.values_hidden;
  // A kind the interface does not know may hold values it cannot write: its counts only.
  const known = KINDS.includes(column.kind);
  const values = known && !hidden && !column.counts_only;
  // All its rows empty, or (a float) none finite: the profile kept no value to show.
  const kept = (column.quantiles?.length ?? 0) > 0 || (column.top?.length ?? 0) > 0;
  const fact = (term: string, answer: ReactNode): JSX.Element => (
    <>
      <dt>{term}</dt>
      <dd>{answer}</dd>
    </>
  );
  return (
    <div className="column-profile">
      <dl className="fact-list">
        {fact(t(`${P}.kind`), wordFor(t, `${P}.kinds.${column.kind}`, column.kind))}
        {fact(t(`${P}.rows`), new Intl.NumberFormat(i18n.language).format(column.rows))}
        {!hidden &&
          column.nulls !== null &&
          fact(
            t(`${P}.nulls`),
            t(`${P}.nullsShare`, {
              nulls: column.nulls,
              share: column.rows === 0 ? 0 : (column.nulls / column.rows) * 100,
            }),
          )}
        {values &&
          column.distinct !== null &&
          fact(t(`${P}.distinct`), t(`${P}.about`, { count: column.distinct }))}
        {values &&
          column.mean !== null &&
          fact(t(`${P}.mean`), profileValue(column.kind, column.mean, i18n.language))}
      </dl>
      {hidden && <p>{t(`${P}.valuesHidden`)}</p>}
      {!hidden && column.counts_only && <p>{t(`${P}.countsOnly`)}</p>}
      {values && column.kind === "other" && <p>{t(`${P}.otherKind`)}</p>}
      {values && column.kind !== "other" && !kept && <p>{t(`${P}.noValues`)}</p>}
      {values && sampled !== null && (
        <p className="second">{t(`${P}.sampled`, { count: sampled })}</p>
      )}
      {values && column.quantiles !== null && column.quantiles.length > 0 && (
        <Deciles kind={column.kind} quantiles={column.quantiles} />
      )}
      {values && column.top !== null && column.top.length > 0 && (
        <Common top={column.top} other={column.other} />
      )}
    </div>
  );
}
