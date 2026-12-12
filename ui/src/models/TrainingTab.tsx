/**
 * A model version's Training data tab: its features in the model's order, its training sets
 * with their spines and feature tables, the inputs of the asset that trained it with the
 * snapshot each read, the tables a policy restricted for that read, and its frozen training
 * profile, a feature at a time.
 *
 * @remarks
 * It shows exactly the lists the version's record holds, which the server filtered for the
 * reader: a table the reader may not read is left out without a trace, and `restricted` is
 * empty unless the reader may see policies. It links only names the answer holds, and asks
 * nothing more to learn what was left out.
 * @packageDocumentation
 */
import { Fragment, type JSX, type ReactNode, useCallback, useId, useState } from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";

import {
  getVersionProfile,
  type ModelProfileOut,
  type ModelRef,
  type ModelTrainingProfileOut,
  type ModelVersionOut,
} from "../api/models";
import { Unknown, When } from "../catalog/cells";
import { ColumnProfileView } from "../catalog/profile/ColumnProfileView";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { wordFor } from "../i18n/serverWord";
import { useResource } from "../shell/useResource";
import { markedText, VisibleText } from "../shell/VisibleText";
import { StatusLabel } from "../status/StatusLabel";
import { TableLink } from "./frame";
import "./versionStrings";

/** The strings of the tab. */
const T = "models.training";

/** Properties of the tab's panels. */
interface PanelProps {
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

/**
 * A table of facts without pages, in its own scrolling region at narrow widths.
 *
 * @param props - The table's name, its column heads and rows.
 * @param props.label - The table's name.
 * @param props.heads - The column heads.
 * @param props.children - The rows.
 * @returns The table.
 */
function FactTable({
  label,
  heads,
  children,
}: {
  readonly label: string;
  readonly heads: readonly string[];
  readonly children: ReactNode;
}): JSX.Element {
  return (
    <div className="list-scroll">
      <table className="list list-static" aria-label={label}>
        <thead>
          <tr>
            {heads.map((head) => (
              <th key={head} scope="col">
                {head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

/**
 * Names as sent, one after another, separated by commas.
 *
 * @param props - The names.
 * @param props.names - The names.
 * @returns The names, or a dash for none.
 */
function Names({ names }: { readonly names: readonly string[] }): JSX.Element {
  const { t } = useTranslation();
  return names.length === 0 ? (
    <Unknown words={t(`${T}.none`)} />
  ) : (
    <code>
      <VisibleText text={names.join(", ")} />
    </code>
  );
}

/**
 * The version's features, in the model's order, with their types.
 *
 * @param props - The version.
 * @param props.version - The version.
 * @returns The panel.
 */
function Features({ version }: { readonly version: ModelVersionOut }): JSX.Element {
  const { t } = useTranslation();
  return (
    <Panel heading={t(`${T}.features`)}>
      {version.features.length === 0 ? (
        <p className="second">{t(`${T}.noFeatures`)}</p>
      ) : (
        <FactTable label={t(`${T}.features`)} heads={[t(`${T}.feature`), t(`${T}.type`)]}>
          {version.features.map((feature) => (
            <tr key={feature.name}>
              <td>
                <span className="row-name">
                  <VisibleText text={feature.name} />
                </span>
              </td>
              <td>
                {feature.type === null ? (
                  <Unknown words={t("models.version.notKnown")} />
                ) : (
                  <code>
                    <VisibleText text={feature.type} />
                  </code>
                )}
              </td>
            </tr>
          ))}
        </FactTable>
      )}
    </Panel>
  );
}

/**
 * Each training set: its parameter, its spine and time column, and its feature tables with the
 * key, time and columns taken from each.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel.
 */
function TrainingSets({ modelRef: ref, version }: PanelProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <Panel heading={t(`${T}.sets`)}>
      {version.training_sets.length === 0 && <p className="second">{t(`${T}.noSets`)}</p>}
      {version.training_sets.map((set) => (
        <div key={set.parameter} className="models-training-set">
          <dl className="fact-list">
            <dt>{t(`${T}.parameter`)}</dt>
            <dd>
              <code>
                <VisibleText text={set.parameter} />
              </code>
            </dd>
            <dt>{t(`${T}.spine`)}</dt>
            <dd>
              <TableLink environment={ref.environment} dotted={set.spine} />
            </dd>
            <dt>{t(`${T}.spineTime`)}</dt>
            <dd>
              <code>
                <VisibleText text={set.time} />
              </code>
            </dd>
          </dl>
          {set.tables.length > 0 && (
            <FactTable
              label={t(`${T}.tablesOf`, { parameter: set.parameter })}
              heads={[t(`${T}.table`), t(`${T}.key`), t(`${T}.time`), t(`${T}.columns`)]}
            >
              {set.tables.map((table) => (
                <tr key={table.table}>
                  <td>
                    <TableLink environment={ref.environment} dotted={table.table} />
                  </td>
                  <td>
                    <Names names={table.key} />
                  </td>
                  <td>
                    {table.time === null ? (
                      <Unknown words={t(`${T}.keepsHistory`)} />
                    ) : (
                      <code>
                        <VisibleText text={table.time} />
                      </code>
                    )}
                  </td>
                  <td>
                    <Names names={table.columns} />
                  </td>
                </tr>
              ))}
            </FactTable>
          )}
        </div>
      ))}
    </Panel>
  );
}

/**
 * The inputs of the asset that trained the version: each parameter, the input's name and kind,
 * and the snapshot of each table its reads saw.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel.
 */
function Inputs({ modelRef: ref, version }: PanelProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <Panel heading={t(`${T}.inputs`)}>
      {version.inputs.length === 0 ? (
        <p className="second">{t(`${T}.noInputs`)}</p>
      ) : (
        <FactTable
          label={t(`${T}.inputs`)}
          heads={[t(`${T}.parameter`), t(`${T}.name`), t(`${T}.kind`), t(`${T}.snapshots`)]}
        >
          {version.inputs.map((input) => (
            <tr key={input.parameter}>
              <td>
                <code>
                  <VisibleText text={input.parameter} />
                </code>
              </td>
              <td>
                <TableLink environment={ref.environment} dotted={input.name} />
              </td>
              <td>{wordFor(t, `${T}.kinds.${input.kind}`, input.kind)}</td>
              <td>
                <ul className="models-snapshots">
                  {Object.entries(input.snapshots).map(([table, snapshot]) => (
                    <li key={table}>
                      <span>
                        <VisibleText text={table} />
                      </span>
                      {snapshot === null ? (
                        <span className="second">{t(`${T}.noSnapshot`)}</span>
                      ) : (
                        <code>
                          <VisibleText text={snapshot} />
                        </code>
                      )}
                    </li>
                  ))}
                </ul>
              </td>
            </tr>
          ))}
        </FactTable>
      )}
    </Panel>
  );
}

/**
 * The tables a row filter or column mask applied to for the training read; no panel when the
 * answer lists none, which is always so for a reader who may not see policies.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel, or nothing.
 */
function Restricted({ modelRef: ref, version }: PanelProps): JSX.Element | null {
  const { t } = useTranslation();
  if (version.restricted.length === 0) {
    return null;
  }
  return (
    <Panel heading={t(`${T}.restricted`)}>
      <p>{t(`${T}.restrictedLine`)}</p>
      <ul className="models-restricted">
        {version.restricted.map((table) => (
          <li key={table}>
            <TableLink environment={ref.environment} dotted={table} />
          </li>
        ))}
      </ul>
    </Panel>
  );
}

/**
 * A training profile's state as a pill: Profiled, Being profiled, Profiling failed, Trained
 * before profiles were kept, or a state a newer server sends, as sent.
 *
 * @param props - The state.
 * @param props.state - The state as the server sent it.
 * @returns The pill.
 */
export function ProfileState({ state }: { readonly state: string }): JSX.Element {
  const { t } = useTranslation();
  switch (state) {
    case "ready":
      return <StatusLabel kind="succeeded" label={t(`${T}.states.ready`)} />;
    case "due":
      return <StatusLabel kind="queued" label={t(`${T}.states.due`)} />;
    case "failed":
      return <StatusLabel kind="failed" label={t(`${T}.states.failed`)} />;
    case "none":
      return <span className="pill pill-neutral">{t(`${T}.states.none`)}</span>;
    default:
      return <StatusLabel kind="other" value={state} />;
  }
}

/**
 * One training set's profile: its rows and sample, and each feature with its kind, rows and
 * empty rows; Show profile opens the feature's whole profile in place, below its row.
 *
 * @param props - The training set's profile.
 * @param props.set - The training set's profile.
 * @returns The set.
 */
function SetProfile({ set }: { readonly set: ModelTrainingProfileOut }): JSX.Element {
  const { t, i18n } = useTranslation();
  const prefix = useId();
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const count = new Intl.NumberFormat(i18n.language);
  const toggle = (name: string): void => {
    setOpen((previous) => {
      const next = new Set(previous);
      if (!next.delete(name)) {
        next.add(name);
      }
      return next;
    });
  };
  const heads = [t(`${T}.feature`), t(`${T}.kind`), t(`${T}.rows`), t(`${T}.empty`)];
  return (
    <div className="models-training-set">
      <h3 className="block-heading">
        <code>
          <VisibleText text={set.parameter} />
        </code>
      </h3>
      <p className="second">
        {set.rows === null
          ? t(`${T}.unreadable`)
          : set.sampled === null
            ? t(`${T}.rowsAll`, { count: set.rows })
            : t(`${T}.rowsSampled`, { count: set.rows, sampled: set.sampled })}
      </p>
      {set.columns.length > 0 && (
        <div className="list-scroll">
          <table
            className="list list-static"
            aria-label={t(`${T}.profileOf`, { parameter: set.parameter })}
          >
            <thead>
              <tr>
                {heads.map((head, index) => (
                  <th key={head} scope="col" className={index >= 2 ? "number" : undefined}>
                    {head}
                  </th>
                ))}
                <th scope="col">
                  <span className="visually-hidden">{t(`${T}.showProfile`)}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {set.columns.map((column, index) => {
                const id = `${prefix}-${String(index)}`;
                const shown = open.has(column.name);
                return (
                  <Fragment key={column.name}>
                    <tr>
                      <td>
                        <span className="row-name">
                          <VisibleText text={column.name} />
                        </span>
                      </td>
                      <td>{wordFor(t, `columnProfile.kinds.${column.kind}`, column.kind)}</td>
                      <td className="number">{count.format(column.rows)}</td>
                      <td className="number">
                        {column.nulls === null ? (
                          <Unknown words={t("models.version.notKnown")} />
                        ) : (
                          count.format(column.nulls)
                        )}
                      </td>
                      <td>
                        <Button
                          className="link-button"
                          aria-expanded={shown}
                          {...(shown ? { "aria-controls": id } : {})}
                          aria-label={t(shown ? `${T}.hideProfileOf` : `${T}.showProfileOf`, {
                            column: markedText(column.name),
                          })}
                          onPress={() => {
                            toggle(column.name);
                          }}
                        >
                          {t(shown ? `${T}.hideProfile` : `${T}.showProfile`)}
                        </Button>
                      </td>
                    </tr>
                    {shown && (
                      <tr id={id} className="models-profile-row">
                        <td colSpan={heads.length + 1}>
                          <ColumnProfileView column={column} sampled={set.sampled} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/**
 * The version's training profile: its state, when it was profiled, and each training set's.
 *
 * @param props - The profile.
 * @param props.profile - The profile.
 * @returns The panel's content.
 */
function ProfileBody({ profile }: { readonly profile: ModelProfileOut }): JSX.Element {
  const { t } = useTranslation();
  return (
    <>
      <dl className="fact-list">
        <dt>{t(`${T}.state`)}</dt>
        <dd>
          <ProfileState state={profile.state} />
        </dd>
        {profile.profiled_at !== null && (
          <>
            <dt>{t(`${T}.profiled`)}</dt>
            <dd>
              <When iso={profile.profiled_at} never="" />
            </dd>
          </>
        )}
      </dl>
      {profile.training_sets.map((set) => (
        <SetProfile key={set.parameter} set={set} />
      ))}
    </>
  );
}

/**
 * Reads the version's training profile and shows it; a failed read says so in the panel and
 * leaves the record.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel.
 */
function Profile({ modelRef: ref, version }: PanelProps): JSX.Element {
  const { t } = useTranslation();
  const number = version.version;
  const load = useCallback(() => getVersionProfile(ref, number), [ref, number]);
  const resource = useResource(load);
  let body: JSX.Element;
  if (resource.data !== undefined) {
    body = <ProfileBody profile={resource.data} />;
  } else if (resource.error === null) {
    body = <ListSkeleton />;
  } else {
    body = <ReadFailed message={resource.error} onRetry={resource.reload} />;
  }
  return <Panel heading={t(`${T}.profile`)}>{body}</Panel>;
}

/** Properties of {@link TrainingTab}. */
export interface TrainingTabProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The version, as read for the page. */
  readonly version: ModelVersionOut;
}

/**
 * Renders the tab's panels: Features, Training sets, Inputs, Restricted (when listed) and
 * Profile.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The tab.
 */
export function TrainingTab({ modelRef, version }: TrainingTabProps): JSX.Element {
  return (
    <div className="panel-stack">
      <Features version={version} />
      <TrainingSets modelRef={modelRef} version={version} />
      <Inputs modelRef={modelRef} version={version} />
      <Restricted modelRef={modelRef} version={version} />
      <Profile modelRef={modelRef} version={version} />
    </div>
  );
}
