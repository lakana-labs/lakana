/**
 * A model's Overview: the pointers that stand on it with their history, the A/B test that runs,
 * how it drifts, and its facts.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";
import { type JSX, useCallback, useId, useState } from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { listAbTests, listPointers, type ModelOut, type ModelRef } from "../api/models";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { When } from "../catalog/cells";
import { DefinedIn } from "../catalog/table/DefinedIn";
import { wordFor } from "../i18n/serverWord";
import { ListHead } from "../shell/ListHead";
import { useResource } from "../shell/useResource";
import { markedText, VisibleText } from "../shell/VisibleText";
import { ArmShares, Commit, Person } from "./frame";
import { abTestPath, versionPath } from "./paths";
import { PointerHistoryDialog } from "./PointerHistoryDialog";
import { DriftState, FormatWord, PointerPill, RunsCodePill } from "./words";
import "./modelStrings";

/** Properties of the Overview's panels. */
interface PanelProps {
  /** The model. */
  readonly modelRef: ModelRef;
}

/**
 * A pointer's name in a sentence: the interface's word for one it knows, else the name.
 *
 * @param t - The translation function.
 * @param pointer - The pointer's name.
 * @returns The words.
 */
function pointerName(t: TFunction, pointer: string): string {
  return wordFor(t, `models.words.pointer.${pointer}`, pointer);
}

/**
 * The panel of the pointers: each with the version it names (a link, wherever that version is
 * listed), when and by which commit and person it was set, and its history in a dialog.
 *
 * @param props - The model.
 * @param props.modelRef - The model.
 * @returns The panel.
 */
function PointersPanel({ modelRef: ref }: PanelProps): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  const load = useCallback(() => listPointers(ref), [ref]);
  const pointers = useResource(load);
  const [history, setHistory] = useState<string | null>(null);
  let body: JSX.Element;
  if (pointers.data === undefined) {
    body =
      pointers.error === null ? (
        <ListSkeleton />
      ) : (
        <ReadFailed message={pointers.error} onRetry={pointers.reload} />
      );
  } else if (pointers.data.items.length === 0) {
    body = (
      <p className="second">
        {t("models.overview.noPointers", { environment: markedText(ref.environment) })}
      </p>
    );
  } else {
    body = (
      <div className="list-scroll">
        <table className="list list-static">
          <ListHead
            columns={[
              t("models.overview.pointer"),
              t("models.overview.version"),
              t("models.overview.set"),
              t("models.overview.commit"),
              t("models.overview.by"),
            ]}
            hidden={[t("models.overview.history")]}
          />
          <tbody>
            {pointers.data.items.map((pointer) => (
              <tr key={pointer.pointer}>
                <td>
                  <PointerPill pointer={pointer.pointer} />
                </td>
                <td className="one-line">
                  <Link to={versionPath(ref, pointer.version)}>
                    {t("models.overview.versionNumber", { version: String(pointer.version) })}
                  </Link>
                </td>
                <td className="one-line">
                  <When iso={pointer.set_at} never="" />
                </td>
                <td>
                  <Commit
                    environment={ref.environment}
                    sha={pointer.commit_sha}
                    projectVersion={pointer.project_version_id}
                  />
                </td>
                <td>
                  <Person name={pointer.deployed_by} />
                </td>
                <td>
                  <Button
                    className="link-button"
                    aria-label={t("models.overview.historyOf", {
                      pointer: markedText(pointer.pointer),
                    })}
                    onPress={() => {
                      setHistory(pointer.pointer);
                    }}
                  >
                    {t("models.overview.history")}
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <h2 className="panel-title" id={heading}>
        {t("models.overview.pointers")}
      </h2>
      {body}
      {history !== null && (
        <PointerHistoryDialog
          modelRef={ref}
          pointer={history}
          onClose={() => {
            setHistory(null);
          }}
        />
      )}
    </section>
  );
}

/**
 * The panel of the A/B test that runs, if one does: its name (a link to its page), its arms with
 * their shares, when it started, and the newest run's sizes. No panel while none runs.
 *
 * @param props - The model.
 * @param props.modelRef - The model.
 * @returns The panel, or nothing.
 */
function RunningTestPanel({ modelRef: ref }: PanelProps): JSX.Element | null {
  const { t, i18n } = useTranslation();
  const heading = useId();
  const load = useCallback(() => listAbTests(ref, null, "running"), [ref]);
  const tests = useResource(load);
  const test = tests.data?.items[0];
  const numbers = new Intl.NumberFormat(i18n.language);
  let body: JSX.Element;
  if (test !== undefined) {
    body = (
      <dl className="fact-list">
        <dt>{t("models.tests.name")}</dt>
        <dd>
          <Link to={abTestPath(ref, test.name)}>
            <VisibleText text={test.name} />
          </Link>
        </dd>
        <dt>{t("models.overview.arms")}</dt>
        <dd>
          <ArmShares arms={test.arms} />
          <span className="second">{t("models.overview.everyoneElse")}</span>
        </dd>
        <dt>{t("models.overview.started")}</dt>
        <dd>
          <When iso={test.started_at} never="" />
        </dd>
        <dt>{t("models.overview.newestSizes")}</dt>
        <dd>
          {test.sizes === null || test.sizes.arms.length === 0 ? (
            t("models.overview.noSizes")
          ) : (
            <ul className="models-sizes">
              {test.sizes.arms.map((size) => (
                <li key={`${size.table}/${size.arm}`}>
                  {t("models.overview.sizeLine", {
                    arm: pointerName(t, size.arm),
                    table: markedText(size.table),
                    entities: numbers.format(size.entities),
                  })}
                </li>
              ))}
            </ul>
          )}
        </dd>
      </dl>
    );
  } else if (tests.error !== null) {
    body = <ReadFailed message={tests.error} onRetry={tests.reload} />;
  } else {
    return null;
  }
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <h2 className="panel-title" id={heading}>
        {t("models.overview.test")}
      </h2>
      {body}
    </section>
  );
}

/**
 * The panel of how the model drifts: the version its newest judged run scored, with its
 * pointers, how many columns need a look and when it was checked.
 *
 * @param props - The model and its reference.
 * @param props.model - The model.
 * @param props.modelRef - The model's reference.
 * @returns The panel.
 */
function DriftPanel({
  model,
  modelRef: ref,
}: PanelProps & { readonly model: ModelOut }): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  const drift = model.drift ?? null;
  let body: JSX.Element;
  if (drift === null) {
    body = <p className="second">{t("models.overview.notScored")}</p>;
  } else {
    const version = drift.version ?? null;
    const named = Object.entries(model.pointers)
      .filter(([, number]) => number === version)
      .map(([pointer]) => pointerName(t, pointer));
    const label =
      version === null
        ? null
        : named.length === 0
          ? t("models.overview.driftVersion", { version: String(version) })
          : t("models.overview.driftVersionNamed", {
              version: String(version),
              pointers: named.join(", "),
            });
    body = (
      <p className="models-drift">
        <DriftState summary={drift} />
        {version !== null && label !== null && <Link to={versionPath(ref, version)}>{label}</Link>}
        {drift.fired > 0 && <span>{t("models.overview.fired", { count: drift.fired })}</span>}
        <span>
          {t("models.overview.checked")} <When iso={drift.checked_at} never="" />
        </span>
      </p>
    );
  }
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <h2 className="panel-title" id={heading}>
        {t("models.overview.drift")}
      </h2>
      {body}
    </section>
  );
}

/**
 * The panel of the model's facts: how many versions it has had, the current one, the newest
 * format (and whether a live version runs code when loaded), when it was last trained and the
 * file that declares it.
 *
 * @param props - The model and its reference.
 * @param props.model - The model.
 * @param props.modelRef - The model's reference.
 * @returns The panel.
 */
function FactsPanel({
  model,
  modelRef: ref,
}: PanelProps & { readonly model: ModelOut }): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  let state: string | null = null;
  if (model.current_version === null) {
    state =
      model.versions === 0 ? t("models.overview.notTrained") : t("models.overview.allDeleted");
  }
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <h2 className="panel-title" id={heading}>
        {t("models.overview.facts")}
      </h2>
      {state !== null && <p>{state}</p>}
      <dl className="fact-list models-facts">
        <dt>{t("models.overview.versions")}</dt>
        <dd>{model.versions}</dd>
        <dt>{t("models.overview.currentVersion")}</dt>
        <dd>
          {model.current_version === null ? (
            t("models.overview.noCurrent")
          ) : (
            <Link to={versionPath(ref, model.current_version)}>
              {t("models.overview.versionNumber", { version: String(model.current_version) })}
            </Link>
          )}
        </dd>
        <dt>{t("models.overview.newestFormat")}</dt>
        <dd>
          {model.latest_format === null ? (
            t("models.list.noFormat")
          ) : (
            <span className="models-format">
              <FormatWord format={model.latest_format} />
            </span>
          )}
          {model.runs_code_versions > 0 && (
            <span className="models-runs-code">
              <RunsCodePill />{" "}
              {t("models.overview.runsCodeCount", { count: model.runs_code_versions })}
            </span>
          )}
        </dd>
        <dt>{t("models.overview.lastTrained")}</dt>
        <dd>
          <When iso={model.trained_at ?? null} never={t("models.list.neverTrained")} />
        </dd>
        {model.defined_by != null && <DefinedIn place={ref} />}
      </dl>
    </section>
  );
}

/** Properties of {@link ModelOverview}. */
export interface ModelOverviewProps {
  /** The model's reference. */
  readonly modelRef: ModelRef;
  /** The model, as read for the page. */
  readonly model: ModelOut;
}

/**
 * Renders the Overview's panels: Pointers, the running A/B test (none while no test runs),
 * Drift and Facts. Each panel reads on its own, and one that fails says so and leaves the rest.
 *
 * @param props - The model.
 * @param props.modelRef - The model's reference.
 * @param props.model - The model.
 * @returns The tab.
 */
export function ModelOverview({ modelRef, model }: ModelOverviewProps): JSX.Element {
  return (
    <div className="panel-stack">
      <PointersPanel modelRef={modelRef} />
      <RunningTestPanel modelRef={modelRef} />
      <DriftPanel modelRef={modelRef} model={model} />
      <FactsPanel modelRef={modelRef} model={model} />
    </div>
  );
}
