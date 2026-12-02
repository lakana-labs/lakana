/**
 * The impact list: what depends on a table or a column, each row with its kind and why, opening
 * the object or the page that holds it. "If this table changes" on the Lineage tab and a
 * column's "Used by" show it.
 *
 * @packageDocumentation
 */
import { type JSX, useEffect, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { GraphNodeOut } from "../../api";
import { ListHead } from "../../shell/ListHead";
import { PendingButton } from "../../shell/PendingButton";
import { VisibleText } from "../../shell/VisibleText";
import { ReadFailed } from "../ReadFailed";
import { builtTables, impactGroups, impactName, impactReason, impactTarget } from "./impact";
import type { ImpactRead } from "./useImpact";
import "./impactStrings";

/** Every kind of node the interface has a word for; another one shows as the server sent it. */
const KINDS: ReadonlySet<string> = new Set<GraphNodeOut["kind"]>([
  "table",
  "column",
  "asset",
  "reference",
  "measure",
  "term",
  "check",
  "row_filter",
  "column_mask",
  "job",
  "connection",
]);

/** Properties of {@link ImpactRows}. */
interface ImpactRowsProps {
  /** The rows' nodes, in order. */
  readonly nodes: readonly GraphNodeOut[];
  /** The scrolling region's name. */
  readonly label: string;
  /** The table each asset builds, by the asset's id. */
  readonly built: ReadonlyMap<string, string>;
  /** The environment the rows' pages are in. */
  readonly environment: string;
}

/**
 * One list: a row per node, its name a link where it has a page to open (a quiet `›` ends the
 * row), plain text where it has none; then its kind and why it is listed. The list scrolls in
 * its own region on a narrow screen.
 *
 * @param props - The nodes, the region's name, the built tables and the environment.
 * @param props.nodes - The rows' nodes.
 * @param props.label - The region's name.
 * @param props.built - The table each asset builds.
 * @param props.environment - The environment the rows' pages are in.
 * @returns The list.
 */
function ImpactRows({ nodes, label, built, environment }: ImpactRowsProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <div
      className="list-scroll"
      role="region"
      aria-label={label}
      // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
    >
      <table className="list impact-list">
        <ListHead
          columns={[t("list.name"), t("table.impact.kind"), t("table.impact.why")]}
          hidden={[t("list.open")]}
        />
        <tbody>
          {nodes.map((node) => {
            const to = impactTarget(node, environment, built);
            const name = <VisibleText text={impactName(t, node)} name />;
            const reason = impactReason(t, node);
            return (
              <tr key={node.id} data-impact={node.id} tabIndex={-1}>
                <td>
                  {to === null ? (
                    <span className="row-name">{name}</span>
                  ) : (
                    <Link className="row-name" to={to}>
                      {name}
                    </Link>
                  )}
                </td>
                <td>
                  {KINDS.has(node.kind) ? (
                    t(`table.impact.kinds.${node.kind}`)
                  ) : (
                    <VisibleText text={node.kind} />
                  )}
                </td>
                <td>
                  {reason !== null &&
                    ("word" in reason ? (
                      <VisibleText text={reason.word} />
                    ) : (
                      <VisibleText text={reason.raw} />
                    ))}
                </td>
                <td>
                  {to !== null && (
                    <span className="chevron" aria-hidden="true">
                      ›
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Properties of {@link ImpactList}. */
export interface ImpactListProps {
  /** What {@link useImpact} read. */
  readonly read: ImpactRead;
  /** What the list is of, for the sentence that says nothing depends on it. */
  readonly subject: "table" | "column";
  /** The environment the rows' pages are in. */
  readonly environment: string;
}

/**
 * What surely depends on the subject, then, when any, what only may use it under "May use this
 * column" with one line that says why; Show more while the server has another page, which moves
 * the focus to the first new row once it arrives. Until the first page arrives it says it reads;
 * a failed read says why with Try again, which reads the first page again, or the next one when
 * rows are shown. A Show more whose page brings no row, or fails, moves no focus later.
 *
 * @param props - The read, the subject and the environment.
 * @param props.read - What {@link useImpact} read.
 * @param props.subject - A table or a column.
 * @param props.environment - The environment the rows' pages are in.
 * @returns The list.
 */
export function ImpactList({ read, subject, environment }: ImpactListProps): JSX.Element {
  const { t } = useTranslation();
  const { nodes, edges, more, loadingMore, error, loadMore, reload } = read;
  const groups = useMemo(() => impactGroups(nodes ?? []), [nodes]);
  const built = useMemo(() => builtTables(nodes ?? [], edges), [nodes, edges]);
  const holder = useRef<HTMLDivElement>(null);
  // The rows shown when Show more was pressed: the first row not among them takes the focus.
  const before = useRef<ReadonlySet<string> | null>(null);
  const shown = [...groups.sure, ...groups.mayUse];
  useEffect(() => {
    const seen = before.current;
    const fresh = seen === null ? undefined : shown.find((node) => !seen.has(node.id));
    if (fresh === undefined) {
      // The page arrived with nothing new, or failed: rows that come later take no focus.
      if (!loadingMore) {
        before.current = null;
      }
      return;
    }
    before.current = null;
    // The rows are rendered whenever a new one is found, so its row is there.
    const row = (holder.current as HTMLElement).querySelector(
      `tr[data-impact="${CSS.escape(fresh.id)}"]`,
    ) as HTMLElement;
    // Its link where it opens something; else the row itself, which takes the focus by script.
    (row.querySelector<HTMLElement>("a") ?? row).focus();
  });
  // Reads the next page; the first row it brings takes the focus, since the button may go.
  const next = (): void => {
    before.current = new Set(shown.map((node) => node.id));
    loadMore();
  };
  if (nodes === undefined) {
    return error === null ? (
      <p role="status">{t("table.impact.reading")}</p>
    ) : (
      <ReadFailed message={error} onRetry={reload} />
    );
  }
  return (
    <div className="impact" ref={holder}>
      {groups.sure.length > 0 && (
        <ImpactRows
          nodes={groups.sure}
          label={t("table.impact.label")}
          built={built}
          environment={environment}
        />
      )}
      {groups.mayUse.length > 0 && (
        <>
          <h3 className="block-subheading">{t("table.impact.mayUseHeading")}</h3>
          <p className="second">{t("table.impact.mayUseLine")}</p>
          <ImpactRows
            nodes={groups.mayUse}
            label={t("table.impact.mayUseLabel")}
            built={built}
            environment={environment}
          />
        </>
      )}
      {shown.length === 0 && !more && (
        <p>{t(subject === "table" ? "table.impact.noneTable" : "table.impact.noneColumn")}</p>
      )}
      {error !== null ? (
        <ReadFailed message={error} onRetry={next} />
      ) : (
        more && (
          <div className="button-row impact-more">
            <PendingButton className="button" pending={loadingMore} onPress={next}>
              {t("table.impact.showMore")}
            </PendingButton>
          </div>
        )
      )}
    </div>
  );
}
