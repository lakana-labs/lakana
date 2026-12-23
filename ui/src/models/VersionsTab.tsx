/**
 * A model's Versions tab: every version, newest first, a page at a time, each with its pointers,
 * format, when and by whom it was stored, how it drifts and its first metrics. A box on each live
 * version picks it for Compare; the picked versions live in the address (`?pick=3,5`).
 *
 * @packageDocumentation
 */
import { type JSX, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";

import { listModelVersions, type ModelRef, type ModelVersionOut } from "../api/models";
import { openFromCell, Unknown, When } from "../catalog/cells";
import { useCursorPages } from "../catalog/views/useCursorPages";
import { ViewList } from "../catalog/views/ViewList";
import { markedText } from "../shell/VisibleText";
import { parseVersions } from "./compareVersions";
import { HeadRow, Person } from "./frame";
import { comparePath, versionPath } from "./paths";
import { DriftState, FormatWord, PointerPill, RunsCodePill } from "./words";
import "./modelStrings";

/** How many metrics the list shows as columns. */
const METRIC_COLUMNS = 3;

/** Properties of {@link VersionRow}. */
interface VersionRowProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version. */
  readonly version: ModelVersionOut;
  /** The metrics shown as columns, by name. */
  readonly metrics: readonly string[];
  /** Whether the version is picked for Compare. */
  readonly picked: boolean;
  /** Picks the version for Compare, or leaves it out again. */
  readonly onPick: (version: number, picked: boolean) => void;
}

/**
 * One version's row: a live one opens its page, a deleted one is plain text marked Deleted.
 *
 * @param props - The model, the version, the metric columns and whether it is picked.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @param props.metrics - The metric columns.
 * @param props.picked - Whether it is picked for Compare.
 * @param props.onPick - Picks it, or leaves it out.
 * @returns The row.
 */
function VersionRow({
  modelRef: ref,
  version,
  metrics,
  picked,
  onPick,
}: VersionRowProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const numbers = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 4 });
  const live = version.deleted_at === null;
  return (
    // Cells with hover text sit above the row's link overlay so the pointer reaches them; a plain
    // click on one is handed to the link. The keyboard has the link.
    <tr onClick={live ? openFromCell : undefined}>
      <td className="models-pick">
        {live && (
          <input
            type="checkbox"
            checked={picked}
            aria-label={t("models.compare.pick", { version: version.version })}
            onChange={(event) => {
              onPick(version.version, event.target.checked);
            }}
          />
        )}
      </td>
      <td>
        {live ? (
          <Link className="row-name" to={versionPath(ref, version.version)}>
            {version.version}
          </Link>
        ) : (
          <span className="models-deleted">
            <span className="row-name">{version.version}</span>
            <span className="pill pill-neutral">{t("models.versions.deleted")}</span>
          </span>
        )}
      </td>
      <td>
        {version.pointers.length === 0 ? (
          <Unknown words={t("models.version.noPointers")} />
        ) : (
          <span className="models-pills">
            {version.pointers.map((pointer) => (
              <PointerPill key={pointer} pointer={pointer} />
            ))}
          </span>
        )}
      </td>
      <td>
        <span className="models-format">
          <FormatWord format={version.format} />
          {version.runs_code && <RunsCodePill />}
        </span>
      </td>
      <td className="one-line">
        <When iso={version.created_at} never="" />
      </td>
      <td>
        <Person name={version.created_by} />
      </td>
      <td>
        <DriftState summary={version.drift} />
      </td>
      {metrics.map((name) => {
        const value = Object.hasOwn(version.metrics, name) ? version.metrics[name] : undefined;
        return (
          <td key={name} className="number">
            {value === undefined ? (
              <Unknown words={t("models.versions.noMetric")} />
            ) : (
              numbers.format(value)
            )}
          </td>
        );
      })}
      <td>
        {live && (
          <span className="chevron" aria-hidden="true">
            ›
          </span>
        )}
      </td>
    </tr>
  );
}

/**
 * Renders the versions with Show more while the server has another page. The metric columns are
 * the first three metrics of the newest live version that logged any, in its order, and stay the
 * same on every page.
 *
 * @param props - The model.
 * @param props.modelRef - The model.
 * @returns The tab.
 */
export function VersionsTab({ modelRef: ref }: { readonly modelRef: ModelRef }): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback((cursor: string | null) => listModelVersions(ref, cursor), [ref]);
  const pages = useCursorPages("versions", load);
  const versions = pages.items ?? [];
  // A deleted version may keep no metrics; the newest live one that logged some names them.
  const named = versions.find(
    (version) => version.deleted_at === null && Object.keys(version.metrics).length > 0,
  );
  const metrics = Object.keys(named?.metrics ?? {}).slice(0, METRIC_COLUMNS);
  const [search, setSearch] = useSearchParams();
  const picked = parseVersions(search.get("pick") ?? "") ?? [];
  const pick = (version: number, on: boolean): void => {
    const next = on ? [...picked, version] : picked.filter((each) => each !== version);
    const query = new URLSearchParams(search);
    if (next.length === 0) {
      query.delete("pick");
    } else {
      query.set("pick", next.join(","));
    }
    // At once, not in a transition: the box shows what the address holds, so it must not lag.
    setSearch(query, { replace: true, flushSync: true });
  };
  return (
    <ViewList
      pages={pages}
      rowCount={versions.length}
      empty={t("models.versions.none")}
      region={t("models.versions.region")}
      rowsOpen
      scroll="models-scroll"
      toolbar={{
        count: "models.versions",
        filters: (
          <Link className="button" to={comparePath(ref, picked)}>
            {picked.length === 0
              ? t("models.compare.link")
              : t("models.compare.linkCount", { count: picked.length })}
          </Link>
        ),
      }}
      head={
        <HeadRow
          open
          columns={[
            { label: t("models.compare.picked"), hidden: true },
            { label: t("models.versions.version") },
            { label: t("models.versions.pointers") },
            { label: t("models.versions.format") },
            { label: t("models.versions.created") },
            { label: t("models.versions.createdBy") },
            { label: t("models.versions.drift") },
            ...metrics.map((name) => ({ label: markedText(name), number: true })),
          ]}
        />
      }
    >
      {versions.map((version) => (
        <VersionRow
          key={version.version}
          modelRef={ref}
          version={version}
          metrics={metrics}
          picked={picked.includes(version.version)}
          onPick={pick}
        />
      ))}
    </ViewList>
  );
}
