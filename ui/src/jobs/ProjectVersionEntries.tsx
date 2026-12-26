/**
 * The assets and checks of a project version's page, in the manifest's order, each whose SQL can
 * be shown opening it in a dialog (`?asset=<table>`, `?check=<name>`), and why the others are not
 * shown. It loads with its own chunk, after the page's facts and headings.
 *
 * @packageDocumentation
 */
import type { JSX, ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { VersionAssetOut, VersionCheckOut } from "../api/projectVersions";
import { Unknown } from "../catalog/cells";
import { useDialogLink } from "../shell/addressDialog";
import { VisibleText } from "../shell/VisibleText";
import "./projectVersionStrings";
import { ownWords, sqlShown, SqlWords, type VersionEntry } from "./versionSql";

/** What a check's failure does, in words this interface has; another is shown as sent. */
const FAILURE_WORDS: readonly string[] = ["block", "warn", "keep"];

/** Properties of {@link EntryName}. */
interface EntryNameProps {
  /** Whether it is an asset (named by its table) or a check (by its name). */
  readonly kind: "asset" | "check";
  /** The asset's table or the check's name. */
  readonly name: string;
}

/**
 * The name as the link that opens its SQL in the dialog of the address.
 *
 * @param props - The entry.
 * @param props.kind - Asset or check.
 * @param props.name - The table or the name.
 * @returns The link.
 */
function EntryLink({ kind, name }: EntryNameProps): JSX.Element {
  const { t } = useTranslation();
  const link = useDialogLink(kind, name);
  return (
    <Link className="row-name" {...link}>
      <VisibleText text={name} />
      <span className="visually-hidden"> {t("jobs.version.openSql")}</span>
    </Link>
  );
}

/** Properties of {@link EntryRow}. */
interface EntryRowProps extends EntryNameProps {
  /** The asset or check. */
  readonly entry: VersionEntry;
  /**
   * Whether an earlier entry has the same name: the server opens the first of them, so this one
   * cannot be opened on its own.
   */
  readonly shadowed: boolean;
  /** The cells between the name and the SQL. */
  readonly children: ReactNode;
}

/**
 * One row: the name (a link when its SQL can be opened, plain text otherwise), the cells given,
 * whether the SQL is shown or why not, and a quiet `›` on a row that opens.
 *
 * @param props - The entry and its cells.
 * @param props.kind - Asset or check.
 * @param props.name - The table or the name.
 * @param props.entry - The asset or check.
 * @param props.shadowed - Whether an earlier entry has the same name.
 * @param props.children - The cells between the name and the SQL.
 * @returns The row.
 */
function EntryRow({ kind, name, entry, shadowed, children }: EntryRowProps): JSX.Element {
  const { t } = useTranslation();
  const opens = sqlShown(entry) && !shadowed;
  return (
    <tr>
      <td>
        {opens ? (
          <EntryLink kind={kind} name={name} />
        ) : (
          <span className="row-name">
            <VisibleText text={name} />
          </span>
        )}
      </td>
      {children}
      <td>
        {sqlShown(entry) && shadowed ? t("jobs.version.sql.sameName") : <SqlWords entry={entry} />}
      </td>
      <td>
        {opens && (
          <span className="chevron" aria-hidden="true">
            ›
          </span>
        )}
      </td>
    </tr>
  );
}

/**
 * Whether an entry before `index` has the same key, compared exactly, as the server compares it.
 *
 * @param keys - Every entry's key, in order.
 * @param key - The entry's key.
 * @param index - The entry's place.
 * @returns True when an earlier entry has the same key.
 */
function shadowedAt(keys: readonly string[], key: string, index: number): boolean {
  return keys.indexOf(key) < index;
}

/** Properties of {@link EntryTable}. */
interface EntryTableProps {
  /** The scrolling region's name. */
  readonly region: string;
  /** The column heads after the name's. */
  readonly heads: readonly string[];
  /** The name's column head. */
  readonly nameHead: string;
  /** The rows. */
  readonly children: ReactNode;
}

/**
 * A list in its own scrolling region, so that a narrow window scrolls it and not the page.
 *
 * @param props - The region's name, the heads and the rows.
 * @param props.region - The region's name.
 * @param props.heads - The column heads after the name's.
 * @param props.nameHead - The name's column head.
 * @param props.children - The rows.
 * @returns The list.
 */
function EntryTable({ region, heads, nameHead, children }: EntryTableProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <div
      className="list-scroll"
      role="region"
      aria-label={region}
      // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
    >
      <table className="list">
        <thead>
          <tr>
            <th scope="col">{nameHead}</th>
            {heads.map((head) => (
              <th scope="col" key={head}>
                {head}
              </th>
            ))}
            <th scope="col">{t("jobs.version.columns.sql")}</th>
            <th scope="col">
              <span className="visually-hidden">{t("list.open")}</span>
            </th>
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

/** What Lakana 0.25.0 and earlier stored as the materialization of a table that a run appends to. */
const APPENDED = "incremental";

/**
 * Names a materialization in the words of today.
 *
 * @param materialize - The materialization, as the manifest stores it.
 * @returns `table` for a table appended to in the words of before; else what the manifest says.
 */
function storedAs(materialize: string): string {
  return materialize === APPENDED ? "table" : materialize;
}

/**
 * How a run writes the asset's table, as the asset's own header names it. A view has no rows of its
 * own and an artifact is no table, so neither has a mode, whatever the manifest says.
 *
 * @param props - The asset.
 * @param props.asset - The asset.
 * @returns The mode, or a dash with the reason in words.
 */
function WriteMode({ asset }: { readonly asset: VersionAssetOut }): JSX.Element {
  const { t } = useTranslation();
  if (asset.materialize === "view" || (asset.output ?? "table") !== "table") {
    return <Unknown words={t("jobs.version.noWrite")} />;
  }
  const write = asset.write ?? (asset.materialize === APPENDED ? "append" : undefined);
  return write === undefined ? (
    <Unknown words={t("jobs.version.noValue")} />
  ) : (
    <VisibleText text={write} />
  );
}

/** Properties of {@link AssetList}. */
export interface AssetListProps {
  /** The version's assets, in the manifest's order. */
  readonly assets: readonly VersionAssetOut[];
}

/**
 * The version's assets: table, materialization, write mode, owner (from the header's metadata, when it is a
 * name) and whether the SQL is shown; a sentence for a version without assets.
 *
 * @param props - The assets.
 * @param props.assets - The assets, in order.
 * @returns The list, or the sentence.
 */
export function AssetList({ assets }: AssetListProps): JSX.Element {
  const { t } = useTranslation();
  if (assets.length === 0) {
    return <p className="empty">{t("jobs.version.noAssets")}</p>;
  }
  const tables = assets.map((asset) => asset.table);
  return (
    <EntryTable
      region={t("jobs.version.assetsRegion")}
      nameHead={t("jobs.version.columns.table")}
      heads={[
        t("jobs.version.columns.materialize"),
        t("jobs.version.columns.write"),
        t("jobs.version.columns.owner"),
      ]}
    >
      {assets.map((asset, index) => {
        const owner = asset.metadata?.owner;
        return (
          <EntryRow
            // The manifest is the project's: two entries may share a table.
            key={index}
            kind="asset"
            name={asset.table}
            entry={asset}
            shadowed={shadowedAt(tables, asset.table, index)}
          >
            <td>
              {asset.materialize === undefined ? (
                <Unknown words={t("jobs.version.noValue")} />
              ) : (
                <VisibleText text={storedAs(asset.materialize)} />
              )}
            </td>
            <td>
              <WriteMode asset={asset} />
            </td>
            <td>
              {typeof owner === "string" ? (
                <VisibleText text={owner} />
              ) : (
                <Unknown words={t("jobs.version.noOwner")} />
              )}
            </td>
          </EntryRow>
        );
      })}
    </EntryTable>
  );
}

/** Properties of {@link CheckList}. */
export interface CheckListProps {
  /** The version's checks, in the manifest's order; at least one. */
  readonly checks: readonly VersionCheckOut[];
}

/**
 * The version's checks: name, table, what a failure does and whether the SQL is shown. Of two
 * checks with one name, only the first opens: the server finds a check by its name.
 *
 * @param props - The checks.
 * @param props.checks - The checks, in order.
 * @returns The list.
 */
export function CheckList({ checks }: CheckListProps): JSX.Element {
  const { t } = useTranslation();
  const names = checks.map((check) => check.name);
  return (
    <EntryTable
      region={t("jobs.version.checksRegion")}
      nameHead={t("jobs.version.columns.name")}
      heads={[t("jobs.version.columns.table"), t("jobs.version.columns.onFailure")]}
    >
      {checks.map((check, index) => (
        <EntryRow
          // Two checks may share a name.
          key={index}
          kind="check"
          name={check.name}
          entry={check}
          shadowed={shadowedAt(names, check.name, index)}
        >
          <td>
            <VisibleText text={check.table} />
          </td>
          <td>
            {check.on_failure === undefined ? (
              <Unknown words={t("jobs.version.noValue")} />
            ) : FAILURE_WORDS.includes(check.on_failure) ? (
              t(`jobs.version.onFailure.${check.on_failure}`)
            ) : (
              <VisibleText text={check.on_failure} />
            )}
          </td>
        </EntryRow>
      ))}
    </EntryTable>
  );
}

/** Properties of {@link WithheldNotes}. */
export interface WithheldNotesProps {
  /** Every asset and check of the version. */
  readonly entries: readonly VersionEntry[];
}

/**
 * Under the lists, the server's sentence for each reason some SQL is not shown, once each: what
 * to do about it. Nothing when every SQL can be shown.
 *
 * @param props - The entries.
 * @param props.entries - Every asset and check.
 * @returns The notes, or nothing.
 */
export function WithheldNotes({ entries }: WithheldNotesProps): JSX.Element | null {
  const { t } = useTranslation();
  const sentences = [
    ...new Set(
      entries.flatMap((entry) =>
        !sqlShown(entry) && ownWords(entry) && entry.content_message !== null
          ? [entry.content_message]
          : [],
      ),
    ),
  ];
  if (sentences.length === 0) {
    return null;
  }
  return (
    <section className="flat-panel jobs-version-notes">
      <h2 className="panel-title">{t("jobs.version.withheldTitle")}</h2>
      {sentences.map((sentence) => (
        <p key={sentence}>
          <VisibleText text={sentence} />
        </p>
      ))}
    </section>
  );
}
