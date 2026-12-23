/**
 * A model's Compare page: versions side by side on their metrics and params, then the team's own
 * comparison tables on outcomes (Champion against Challenger, and the arms of an A/B test).
 * Numbers only, in tables; the page reads, and changes nothing.
 *
 * @packageDocumentation
 */
import "./models.css";

import { type JSX, type ReactNode, useCallback, useId } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";

import { pageWalk } from "../api";
import {
  getModel,
  getModelVersion,
  listModelVersions,
  type ModelRef,
  type ModelVersionOut,
} from "../api/models";
import { Unknown } from "../catalog/cells";
import { Page } from "../shell/Page";
import { useResource } from "../shell/useResource";
import { VisibleText } from "../shell/VisibleText";
import {
  MAX_COMPARED,
  MIN_COMPARED,
  parseVersions,
  sideBySide,
  type VersionColumns,
} from "./compareVersions";
import { isRefusal, modelTrail, Unread } from "./frame";
import { OutcomeComparison } from "./OutcomeComparison";
import { modelPath } from "./paths";
import { PointerPill } from "./words";
import "./compareStrings";

/** What the page compares: the versions read, or why there are not enough of them. */
type Compared =
  | { readonly kind: "versions"; readonly versions: readonly ModelVersionOut[] }
  | { readonly kind: "too_few" };

/**
 * The versions to compare when the address names none: the champion and the challenger, or the
 * newest two live versions when either pointer is missing, read page after page until two are
 * found, as a page may hold deleted versions only.
 *
 * @param ref - The model.
 * @returns The versions' numbers; fewer than two when the model has fewer live versions.
 */
async function defaultVersions(ref: ModelRef): Promise<number[]> {
  const model = await getModel(ref);
  const champion = model.pointers["champion"];
  const challenger = model.pointers["challenger"];
  if (champion !== undefined && challenger !== undefined && champion !== challenger) {
    return [champion, challenger];
  }
  const live: number[] = [];
  const walk = pageWalk();
  let cursor: string | null = null;
  do {
    const page = await listModelVersions(ref, cursor);
    live.push(
      ...page.items
        .filter((version) => version.deleted_at === null)
        .map((version) => version.version),
    );
    cursor = walk(page.nextCursor, page.items.length);
  } while (live.length < MIN_COMPARED && cursor !== null);
  return live.slice(0, MIN_COMPARED);
}

/**
 * Reads the versions to compare, each with its whole record.
 *
 * @param ref - The model.
 * @param named - The versions the address names; null for the default pair.
 * @returns The versions, in the order compared.
 */
async function readCompared(ref: ModelRef, named: readonly number[] | null): Promise<Compared> {
  const numbers = named ?? (await defaultVersions(ref));
  if (numbers.length < MIN_COMPARED) {
    return { kind: "too_few" };
  }
  const versions = await Promise.all(numbers.map((number) => getModelVersion(ref, number)));
  return { kind: "versions", versions };
}

/**
 * A sentence and the way to the Versions tab, where versions are chosen.
 *
 * @param props - The model and the sentences.
 * @param props.modelRef - The model.
 * @param props.children - The sentences.
 * @returns The block.
 */
function PickOnVersions({
  modelRef: ref,
  children,
}: {
  readonly modelRef: ModelRef;
  readonly children: ReactNode;
}): JSX.Element {
  const { t } = useTranslation();
  return (
    <div className="empty">
      {children}
      <Link className="button" to={modelPath(ref, "versions")}>
        {t("models.compare.versionsTab")}
      </Link>
    </div>
  );
}

/**
 * The head of a version's column: its number and the pointers that name it.
 *
 * @param props - The version.
 * @param props.version - The version.
 * @returns The head's content.
 */
function VersionHead({ version }: { readonly version: ModelVersionOut }): JSX.Element {
  const { t } = useTranslation();
  return (
    <span className="models-pills compare-head">
      <span>{t("models.compare.versionHead", { version: version.version })}</span>
      {version.pointers.map((pointer) => (
        <PointerPill key={pointer} pointer={pointer} />
      ))}
    </span>
  );
}

/** Properties of {@link SideBySide}. */
interface SideBySideProps {
  /** The panel's name. */
  readonly heading: string;
  /** The first column's name. */
  readonly first: string;
  /** The versions, one per column. */
  readonly versions: readonly ModelVersionOut[];
  /** The rows: a name and a cell per version. */
  readonly rows: readonly { readonly name: string; readonly cells: readonly ReactNode[] }[];
  /** Whether the cells are numbers, right-aligned. */
  readonly numbers: boolean;
  /** A last column's name and a cell per row; none by default. */
  readonly last?: { readonly label: string; readonly cells: readonly ReactNode[] };
  /** The sentence for no row. */
  readonly none: string;
}

/**
 * A panel with one table: a row per name, a column per version.
 *
 * @param props - The panel's heading, columns and rows.
 * @param props.heading - The panel's name.
 * @param props.first - The first column's name.
 * @param props.versions - The versions.
 * @param props.rows - The rows.
 * @param props.numbers - Whether the cells are numbers.
 * @param props.last - A last column, if any.
 * @param props.none - The sentence for no row.
 * @returns The panel.
 */
function SideBySide({
  heading,
  first,
  versions,
  rows,
  numbers,
  last,
  none,
}: SideBySideProps): JSX.Element {
  const id = useId();
  const kind = numbers ? "number" : undefined;
  return (
    <section className="flat-panel" aria-labelledby={id}>
      <h2 className="panel-title" id={id}>
        {heading}
      </h2>
      {rows.length === 0 ? (
        <p className="second">{none}</p>
      ) : (
        <div className="list-scroll compare-scroll">
          <table className="list list-static" aria-labelledby={id}>
            <thead>
              <tr>
                <th scope="col">{first}</th>
                {versions.map((version) => (
                  <th key={version.version} scope="col" className={kind}>
                    <VersionHead version={version} />
                  </th>
                ))}
                {last !== undefined && <th scope="col">{last.label}</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={row.name}>
                  <th scope="row">
                    <span className="row-name">
                      <VisibleText text={row.name} />
                    </span>
                  </th>
                  {row.cells.map((cell, at) => (
                    // The columns are the versions, in a fixed order.
                    <td key={at} className={kind}>
                      {cell}
                    </td>
                  ))}
                  {last !== undefined && <td>{last.cells[index]}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

/**
 * The versions' Metrics and Params panels.
 *
 * @param props - The versions.
 * @param props.versions - The versions, in the columns' order.
 * @returns The panels.
 */
function VersionTables({
  versions,
}: {
  readonly versions: readonly ModelVersionOut[];
}): JSX.Element {
  const { t, i18n } = useTranslation();
  const numbers = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 6 });
  const columns: VersionColumns = sideBySide(versions);
  const missing = <Unknown words={t("models.compare.notLogged")} />;
  return (
    <>
      <SideBySide
        heading={t("models.compare.metrics")}
        first={t("models.compare.metric")}
        versions={versions}
        numbers
        none={t("models.compare.noMetrics")}
        rows={columns.metrics.map((metric) => ({
          name: metric.name,
          cells: metric.values.map((value) => (value === null ? missing : numbers.format(value))),
        }))}
      />
      <SideBySide
        heading={t("models.compare.params")}
        first={t("models.compare.param")}
        versions={versions}
        numbers={false}
        none={t("models.compare.noParams")}
        rows={columns.params.map((param) => ({
          name: param.name,
          cells: param.values.map((value) =>
            value === null ? missing : <VisibleText text={value} />,
          ),
        }))}
        last={{
          label: t("models.compare.differs"),
          cells: columns.params.map((param) =>
            param.differs ? (
              <span className="pill pill-neutral">{t("models.compare.differs")}</span>
            ) : (
              <span className="pill pill-neutral">{t("models.compare.same")}</span>
            ),
          ),
        }}
      />
    </>
  );
}

/**
 * Reads the versions and shows them side by side, then the outcomes. The outcomes stay when the
 * versions cannot be compared (too few, a deleted one, a read that failed), since the A/B test
 * page links to them; a refusal of any version read shows the area's one permission state, and
 * nothing more is read.
 *
 * @param props - The model and the versions the address names.
 * @param props.modelRef - The model.
 * @param props.named - The versions named; null for the default pair.
 * @returns The page's body.
 */
function Compare({
  modelRef: ref,
  named,
}: {
  readonly modelRef: ModelRef;
  readonly named: readonly number[] | null;
}): JSX.Element {
  const { t } = useTranslation();
  // The address's text keys the read, so the same versions are not read again on each render.
  const key = named === null ? "" : named.join(",");
  const load = useCallback(
    () => readCompared(ref, key === "" ? null : key.split(",").map(Number)),
    [ref, key],
  );
  const resource = useResource(load);
  const compared = resource.data;
  if (compared === undefined && (resource.error === null || isRefusal(resource.failure))) {
    return <Unread modelRef={ref} resource={resource} />;
  }
  let versions: ReactNode;
  const deleted =
    compared?.kind === "versions"
      ? compared.versions.filter((version) => version.deleted_at !== null)
      : [];
  if (compared === undefined) {
    versions = <Unread modelRef={ref} resource={resource} />;
  } else if (compared.kind === "too_few") {
    versions = (
      <PickOnVersions modelRef={ref}>
        <p>{t("models.compare.tooFew")}</p>
      </PickOnVersions>
    );
  } else if (deleted.length > 0) {
    versions = (
      <PickOnVersions modelRef={ref}>
        <p>
          {t("models.compare.deleted", {
            count: deleted.length,
            versions: deleted.map((version) => version.version).join(", "),
          })}
        </p>
        <p>{t("models.compare.deletedNext")}</p>
      </PickOnVersions>
    );
  } else {
    versions = (
      <>
        <p className="second">{t("models.compare.versionsLine")}</p>
        <VersionTables versions={compared.versions} />
      </>
    );
  }
  return (
    <div className="panel-stack">
      {versions}
      <OutcomeComparison modelRef={ref} />
    </div>
  );
}

/** Properties of {@link ComparePage}. */
export interface ComparePageProps {
  /** The model the address names. */
  readonly modelRef: ModelRef;
}

/**
 * The Compare page at `…/compare`, with `?versions=3,5` naming 2 to 5 versions to put side by
 * side; without it, the champion and the challenger, or the newest two live versions. A list
 * that names too few or too many versions, or is no list, says so with the next step and reads
 * nothing.
 *
 * @param props - The model.
 * @param props.modelRef - The model.
 * @returns The page.
 */
export function ComparePage({ modelRef: ref }: ComparePageProps): JSX.Element {
  const { t } = useTranslation();
  const [search] = useSearchParams();
  const text = search.get("versions");
  const named = text === null ? null : parseVersions(text);
  const fits =
    text === null ||
    (named !== null && named.length >= MIN_COMPARED && named.length <= MAX_COMPARED);
  return (
    <Page title={t("models.compare.title")} trail={modelTrail(t, ref, true)}>
      {fits ? (
        <Compare modelRef={ref} named={named} />
      ) : (
        <PickOnVersions modelRef={ref}>
          <p>{t("models.compare.pickCount")}</p>
          <p>{t("models.compare.pickCountNext")}</p>
        </PickOnVersions>
      )}
    </Page>
  );
}
