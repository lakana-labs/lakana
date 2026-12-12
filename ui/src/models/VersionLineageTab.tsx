/**
 * A model version's Lineage tab: the tables it was trained on with the snapshot each read, what
 * the model feeds as the projects declare it, and the scoring runs that used this version, from
 * training data to predictions.
 *
 * @remarks
 * Each part shows only what its answer holds. Trained on takes the version's record, which the
 * server filtered for the reader. Feeds is the declared lineage, whose walk stops at what the
 * reader may not see and counts nothing. Scored by takes the version's feature drift results:
 * a prediction table the reader may not read is not named. Nothing is asked to learn more.
 * @packageDocumentation
 */
import "../catalog/table/table.css";

import { type JSX, type ReactNode, useCallback, useId, useMemo } from "react";
import { useTranslation } from "react-i18next";

import { listDrift, type ModelRef, type ModelVersionOut } from "../api/models";
import { getLineage } from "../api/table";
import { When } from "../catalog/cells";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { boxWidth, useTextMeasure } from "../catalog/table/boxText";
import { layout, mergeGraphs } from "../catalog/table/layout";
import { LineageGraph } from "../catalog/table/LineageGraph";
import { LineageList } from "../catalog/table/LineageList";
import "../catalog/table/lineageStrings";
import { useResource } from "../shell/useResource";
import { markedText, VisibleText } from "../shell/VisibleText";
import { HeadRow, RunLink, TableLink } from "./frame";
import { scoredBy } from "./scoredBy";
import { PointerPill } from "./words";
import "./versionStrings";

/** The strings of the tab. */
const L = "models.lineage";

/** How many assets the drawing of what the model feeds crosses. */
const FEEDS_DEPTH = 2;

/** The most drift results read to find the scoring runs: one page, the route's largest. */
const MOST_RESULTS = 1000;

/** Properties of the tab's parts. */
interface PartProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version. */
  readonly version: ModelVersionOut;
}

/**
 * A flat panel with its heading, named by it.
 *
 * @param props - The heading and the content.
 * @param props.heading - The panel's name.
 * @param props.children - Its content.
 * @returns The panel.
 */
function Panel({
  heading,
  children,
}: {
  readonly heading: string;
  readonly children: ReactNode;
}): JSX.Element {
  const id = useId();
  return (
    <section className="flat-panel" aria-labelledby={id}>
      <h2 className="panel-title" id={id}>
        {heading}
      </h2>
      {children}
    </section>
  );
}

/** One table the version was trained on, and how. */
interface TrainedRow {
  /** The table's dotted name. */
  readonly table: string;
  /** How the training read it, in words. */
  readonly role: string;
  /** The snapshot read: as text; null for none; undefined when the record names none. */
  readonly snapshot: string | null | undefined;
}

/**
 * The tables the version was trained on: each training set's spine and feature tables, then
 * each input, with the snapshot each read, from the record alone.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel.
 */
function TrainedOn({ modelRef: ref, version }: PartProps): JSX.Element {
  const { t } = useTranslation();
  const snapshots = new Map<string, string | null>();
  for (const input of version.inputs) {
    for (const [table, snapshot] of Object.entries(input.snapshots)) {
      snapshots.set(table, snapshot);
    }
  }
  const rows: TrainedRow[] = [];
  const seen = new Set<string>();
  const add = (table: string, role: string): void => {
    if (!seen.has(table)) {
      seen.add(table);
      rows.push({ table, role, snapshot: snapshots.get(table) });
    }
  };
  for (const set of version.training_sets) {
    add(set.spine, t(`${L}.spineOf`, { parameter: set.parameter }));
    for (const table of set.tables) {
      add(table.table, t(`${L}.featureTableOf`, { parameter: set.parameter }));
    }
  }
  for (const input of version.inputs) {
    add(input.name, t(`${L}.input`, { parameter: input.parameter }));
  }
  const heading = t(`${L}.trainedOn`);
  return (
    <Panel heading={heading}>
      {rows.length === 0 ? (
        <p className="second">{t(`${L}.noTraining`)}</p>
      ) : (
        <div className="list-scroll">
          <table className="list list-static" aria-label={heading}>
            <thead>
              <HeadRow
                columns={[
                  { label: t(`${L}.table`) },
                  { label: t(`${L}.role`) },
                  { label: t(`${L}.snapshot`) },
                ]}
              />
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.table}>
                  <td>
                    <TableLink environment={ref.environment} dotted={row.table} />
                  </td>
                  <td>{row.role}</td>
                  <td>
                    {row.snapshot == null ? (
                      <span className="second">{t("models.training.noSnapshot")}</span>
                    ) : (
                      <code>
                        <VisibleText text={row.snapshot} />
                      </code>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

/**
 * What the model feeds, as the projects declare it: the drawing from the model's node two
 * assets downstream, how far it reaches, and the same as a list.
 *
 * @param props - The model.
 * @param props.modelRef - The model.
 * @returns The panel.
 */
function Feeds({ modelRef: ref }: { readonly modelRef: ModelRef }): JSX.Element {
  const { t } = useTranslation();
  const { environment, namespace, name } = ref;
  const dotted = `${namespace}.${name}`;
  const load = useCallback(
    () => getLineage(environment, dotted, "down", FEEDS_DEPTH),
    [environment, dotted],
  );
  const resource = useResource(load);
  const measure = useTextMeasure();
  const down = resource.data;
  const drawn = useMemo(
    () => (down === undefined ? null : layout(down, down, (box) => boxWidth(t, box, measure))),
    [down, measure, t],
  );
  const edges = useMemo(() => (down === undefined ? [] : mergeGraphs(down, down).edges), [down]);
  let body: JSX.Element;
  if (resource.error !== null) {
    body = <ReadFailed message={resource.error} onRetry={resource.reload} />;
  } else if (down === undefined || drawn === null) {
    body = <p role="status">{t("table.lineage.reading")}</p>;
  } else if (drawn.nodes.length <= 1) {
    body = <p className="second">{t(`${L}.feedsNothing`)}</p>;
  } else {
    const reach = Math.max(0, ...down.nodes.map((node) => node.distance));
    body = (
      <>
        {down.next_cursor !== null && <p className="second">{t("table.lineage.cut")}</p>}
        <div
          className="lineage-region"
          role="region"
          aria-label={t(`${L}.feedsRegion`, { name: markedText(dotted) })}
          // The drawing scrolls both ways here, and a scrolling region must be reachable by
          // keyboard (WCAG 2.1.1), so it takes a tab stop.
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
          tabIndex={0}
        >
          <LineageGraph layout={drawn} environment={environment} measure={measure} />
        </div>
        <p className="second">{t(`${L}.reach`, { count: reach })}</p>
        <LineageList
          layout={drawn}
          edges={edges}
          environment={environment}
          lastWrites={null}
          self={t(`${L}.thisModel`)}
        />
      </>
    );
  }
  return <Panel heading={t(`${L}.feeds`)}>{body}</Panel>;
}

/**
 * The scoring runs that used this version in the last 30 days, newest first, from its feature
 * drift results: each with its prediction table, its pointer, its time and how many features
 * fired, and a line on what such a list cannot hold.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel.
 */
function ScoredBy({ modelRef: ref, version }: PartProps): JSX.Element {
  const { t } = useTranslation();
  const number = version.version;
  const load = useCallback(
    () => listDrift(ref, { version: number, kind: "feature" }, null, MOST_RESULTS),
    [ref, number],
  );
  const resource = useResource(load);
  const runs = useMemo(
    () => (resource.data === undefined ? undefined : scoredBy(resource.data.items)),
    [resource.data],
  );
  const heading = t(`${L}.scoredBy`);
  let body: JSX.Element;
  if (resource.error !== null) {
    body = <ReadFailed message={resource.error} onRetry={resource.reload} />;
  } else if (runs === undefined) {
    body = <ListSkeleton />;
  } else if (runs.length === 0) {
    body = <p className="second">{t(`${L}.notScored`)}</p>;
  } else {
    body = (
      <>
        <div className="list-scroll">
          <table className="list list-static" aria-label={heading}>
            <thead>
              <HeadRow
                columns={[
                  { label: t(`${L}.run`) },
                  { label: t(`${L}.predictions`) },
                  { label: t(`${L}.pointer`) },
                  { label: t(`${L}.at`) },
                  { label: t(`${L}.fired`) },
                ]}
              />
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr key={run.runId ?? ""}>
                  <td>
                    <RunLink environment={ref.environment} runId={run.runId} />
                  </td>
                  <td>
                    {run.table === null ? (
                      <span className="second">{t(`${L}.noTable`)}</span>
                    ) : (
                      <TableLink environment={ref.environment} dotted={run.table} />
                    )}
                  </td>
                  <td>
                    {run.pointer === null ? (
                      t(`${L}.noPointer`)
                    ) : (
                      <PointerPill pointer={run.pointer} />
                    )}
                  </td>
                  <td className="one-line">
                    <When iso={run.at} never="" />
                  </td>
                  <td>
                    {run.fired === 0
                      ? t(`${L}.noneFired`)
                      : t("models.overview.fired", { count: run.fired })}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="second">{t(`${L}.scoredNote`)}</p>
      </>
    );
  }
  return <Panel heading={heading}>{body}</Panel>;
}

/** Properties of {@link VersionLineageTab}. */
export interface VersionLineageTabProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version, as read for the page. */
  readonly version: ModelVersionOut;
}

/**
 * Renders the tab's parts in the order data flows: Trained on, Feeds, Scored by.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The tab.
 */
export function VersionLineageTab({ modelRef, version }: VersionLineageTabProps): JSX.Element {
  return (
    <div className="panel-stack">
      <TrainedOn modelRef={modelRef} version={version} />
      <Feeds modelRef={modelRef} />
      <ScoredBy modelRef={modelRef} version={version} />
    </div>
  );
}
