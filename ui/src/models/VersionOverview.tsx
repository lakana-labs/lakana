/**
 * A model version's Overview: its format, the library and class that made it, when, by whom and
 * by which run and commit it was stored, the pointers that name it, how it drifts, where its
 * params and metrics are kept, its files, and its metrics and params.
 *
 * @packageDocumentation
 */
import { type JSX, useId, useState } from "react";
import { useTranslation } from "react-i18next";

import type { ModelRef, ModelVersionOut } from "../api/models";
import { VersionFiles } from "../catalog/artifact/VersionFiles";
import { Unknown, When } from "../catalog/cells";
import { VisibleText } from "../shell/VisibleText";
import { Commit, Person, RunLink } from "./frame";
import { DriftState, FormatWord, PointerPill } from "./words";
import "./versionStrings";

/** Properties of the Overview's panels. */
interface PanelProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version. */
  readonly version: ModelVersionOut;
}

/**
 * Where the version's params and metrics are kept: rows of the model's two tables, not written
 * yet, or nothing for a version stored before they were kept.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The fact, or nothing.
 */
function Tracked({ modelRef: ref, version }: PanelProps): JSX.Element | null {
  const { t } = useTranslation();
  if (version.tracked === null) {
    return null;
  }
  // i18next marks the names it puts into the sentence.
  const name = `${ref.namespace}.${ref.name}`;
  return (
    <>
      <dt>{t("models.version.tracked")}</dt>
      <dd>
        {version.tracked
          ? t("models.version.trackedRows", {
              params: `${name}__params`,
              metrics: `${name}__metrics`,
            })
          : t("models.version.notTracked")}
      </dd>
    </>
  );
}

/**
 * The version's facts.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel.
 */
function Facts({ modelRef: ref, version }: PanelProps): JSX.Element {
  const { t } = useTranslation();
  const library =
    version.library === null
      ? null
      : version.library_version === null
        ? version.library
        : t("models.version.libraryVersion", {
            library: version.library,
            version: version.library_version,
          });
  return (
    <section className="flat-panel" aria-label={t("models.version.facts")}>
      <dl className="fact-list">
        <dt>{t("models.version.format")}</dt>
        <dd>
          <FormatWord format={version.format} />
        </dd>
        <dt>{t("models.version.library")}</dt>
        <dd>
          {library === null ? (
            <Unknown words={t("models.version.notKnown")} />
          ) : (
            <VisibleText text={library} />
          )}
        </dd>
        <dt>{t("models.version.modelClass")}</dt>
        <dd>
          {version.model_class === null ? (
            <Unknown words={t("models.version.notKnown")} />
          ) : (
            <code>
              <VisibleText text={version.model_class} />
            </code>
          )}
        </dd>
        <dt>{t("models.version.created")}</dt>
        <dd>
          <When iso={version.created_at} never="" />
        </dd>
        <dt>{t("models.version.createdBy")}</dt>
        <dd>
          <Person name={version.created_by} />
        </dd>
        <dt>{t("models.version.run")}</dt>
        <dd>
          <RunLink environment={ref.environment} runId={version.run_id} />
        </dd>
        <dt>{t("models.version.commit")}</dt>
        <dd>
          <Commit
            environment={ref.environment}
            sha={version.commit_sha}
            projectVersion={version.project_version_id}
          />
        </dd>
        <dt>{t("models.version.pointers")}</dt>
        <dd>
          {version.pointers.length === 0 ? (
            t("models.version.noPointers")
          ) : (
            <span className="models-pills">
              {version.pointers.map((pointer) => (
                <PointerPill key={pointer} pointer={pointer} />
              ))}
            </span>
          )}
        </dd>
        <dt>{t("models.version.drift")}</dt>
        <dd>
          <DriftState summary={version.drift} />
        </dd>
        <Tracked modelRef={ref} version={version} />
        {version.deleted_at !== null && (
          <>
            <dt>{t("models.version.deleted")}</dt>
            <dd>
              <When iso={version.deleted_at} never="" /> <Person name={version.deleted_by} />
            </dd>
          </>
        )}
      </dl>
    </section>
  );
}

/**
 * The version's files, with Download and the command that downloads them all, as on the
 * Catalog's Versions tab; a deleted version keeps none, so it has no panel.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel, or nothing.
 */
function Files({ modelRef: ref, version }: PanelProps): JSX.Element | null {
  const { t } = useTranslation();
  const heading = useId();
  const files = useId();
  const [gone, setGone] = useState<string | null>(null);
  if (version.deleted_at !== null) {
    return null;
  }
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <h2 className="panel-title" id={heading}>
        {t("models.version.files")}
      </h2>
      {gone === null ? (
        <VersionFiles place={ref} version={version.version} id={files} onGone={setGone} />
      ) : (
        <p className="step-error" role="alert">
          {gone}
        </p>
      )}
    </section>
  );
}

/** One named value of a list of metrics or params. */
interface NamedValue {
  /** The name the training asset logged it under. */
  readonly name: string;
  /** The value as shown. */
  readonly value: string;
}

/**
 * A panel of named values: the version's metrics or its params, every one of them, in the order
 * the training asset logged them.
 *
 * @param props - The panel's heading, its rows and what to say for none.
 * @param props.heading - The panel's name.
 * @param props.rows - The values.
 * @param props.none - The sentence for no value.
 * @param props.numbers - Whether the values are numbers, right-aligned.
 * @returns The panel.
 */
function ValuesPanel({
  heading,
  rows,
  none,
  numbers,
}: {
  readonly heading: string;
  readonly rows: readonly NamedValue[];
  readonly none: string;
  readonly numbers: boolean;
}): JSX.Element {
  const { t } = useTranslation();
  const id = useId();
  return (
    <section className="flat-panel" aria-labelledby={id}>
      <h2 className="panel-title" id={id}>
        {heading}
      </h2>
      {rows.length === 0 ? (
        <p className="second">{none}</p>
      ) : (
        <div className="list-scroll">
          <table className="list list-static" aria-labelledby={id}>
            <thead>
              <tr>
                <th scope="col">{t("models.version.name")}</th>
                <th scope="col" className={numbers ? "number" : undefined}>
                  {t("models.version.value")}
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.name}>
                  <td>
                    <span className="row-name">
                      <VisibleText text={row.name} />
                    </span>
                  </td>
                  <td className={numbers ? "number" : undefined}>
                    {numbers ? row.value : <VisibleText text={row.value} />}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

/** Properties of {@link VersionOverview}. */
export interface VersionOverviewProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version, as read for the page. */
  readonly version: ModelVersionOut;
}

/**
 * Renders the Overview's panels: Facts, Files, Metrics and Params.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The tab.
 */
export function VersionOverview({ modelRef, version }: VersionOverviewProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const numbers = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 6 });
  const metrics = Object.entries(version.metrics).map(([name, value]) => ({
    name,
    value: numbers.format(value),
  }));
  const params = Object.entries(version.params).map(([name, value]) => ({
    name,
    value: String(value),
  }));
  return (
    <div className="panel-stack">
      <Facts modelRef={modelRef} version={version} />
      <ValuesPanel
        heading={t("models.version.metrics")}
        rows={metrics}
        none={t("models.version.noMetrics")}
        numbers
      />
      <ValuesPanel
        heading={t("models.version.params")}
        rows={params}
        none={t("models.version.noParams")}
        numbers={false}
      />
      <Files modelRef={modelRef} version={version} />
    </div>
  );
}
