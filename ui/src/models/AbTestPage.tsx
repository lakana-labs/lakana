/**
 * An A/B test's page: its state, arms and shares, when it started and ended, the group sizes of
 * its newest scoring run, its history and the sizes of every run.
 *
 * @packageDocumentation
 */
import "./models.css";

import { type JSX, useCallback, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { abTestHistory, abTestRuns, getAbTest, type AbTestOut, type ModelRef } from "../api/models";
import { When } from "../catalog/cells";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { useCursorPages } from "../catalog/views/useCursorPages";
import { ViewList } from "../catalog/views/ViewList";
import { Page } from "../shell/Page";
import { useResource } from "../shell/useResource";
import { markedText } from "../shell/VisibleText";
import {
  ArmShares,
  Commit,
  HeadRow,
  isRefusal,
  modelTrail,
  Person,
  Refused,
  RunLink,
  TableLink,
} from "./frame";
import { comparePath } from "./paths";
import { ChangeWord, PointerPill, shareText, TestStatus } from "./words";
import "./modelStrings";

/** Properties of the test's panels. */
interface PanelProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The test. */
  readonly test: AbTestOut;
}

/**
 * The line that counts the prediction tables the reader may not read, never naming them.
 *
 * @param props - The count.
 * @param props.count - How many tables are left out.
 * @returns The line, or nothing when none is.
 */
function HiddenTables({ count }: { readonly count: number }): JSX.Element | null {
  const { t } = useTranslation();
  return count > 0 ? <p className="second">{t("models.test.hidden", { count })}</p> : null;
}

/**
 * The test's facts: its state, its arms with their shares, when, by which commit and by whom it
 * started, and when it ended.
 *
 * @param props - The model and the test.
 * @param props.modelRef - The model.
 * @param props.test - The test.
 * @returns The panel.
 */
function FactsPanel({ modelRef: ref, test }: PanelProps): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <h2 className="panel-title" id={heading}>
        {t("models.test.facts")}
      </h2>
      <dl className="fact-list">
        <dt>{t("models.test.status")}</dt>
        <dd>
          <TestStatus status={test.status} />
        </dd>
        <dt>{t("models.test.arms")}</dt>
        <dd>
          <ArmShares arms={test.arms} />
          <span className="second">{t("models.overview.everyoneElse")}</span>
        </dd>
        <dt>{t("models.test.started")}</dt>
        <dd>
          <When iso={test.started_at} never="" />{" "}
          <span className="models-started">
            {t("models.test.atCommit")}{" "}
            <Commit environment={ref.environment} sha={test.started_commit} projectVersion={null} />
            {test.started_by !== null && (
              <>
                {" "}
                {t("models.test.byPerson")} <Person name={test.started_by} />
              </>
            )}
          </span>
        </dd>
        <dt>{t("models.test.ended")}</dt>
        <dd>
          <When iso={test.ended_at} never={t("models.tests.notEnded")} />
        </dd>
      </dl>
    </section>
  );
}

/**
 * The group sizes of the newest scoring run: per prediction table and arm, its entities and rows;
 * the tables the reader may not read are only counted.
 *
 * @param props - The model and the test.
 * @param props.modelRef - The model.
 * @param props.test - The test.
 * @returns The panel.
 */
function SizesPanel({ modelRef: ref, test }: PanelProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const heading = useId();
  const numbers = new Intl.NumberFormat(i18n.language);
  const sizes = test.sizes;
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <h2 className="panel-title" id={heading}>
        {t("models.test.sizes")}
      </h2>
      {sizes === null ? (
        <p className="second">{t("models.test.noRun")}</p>
      ) : (
        <>
          <p className="second">
            {t("models.test.sizesOf")} <When iso={sizes.recorded_at} never="" />
            {" · "}
            <RunLink environment={ref.environment} runId={sizes.run_id} />
          </p>
          <div className="list-scroll">
            <table className="list list-static">
              <thead>
                <HeadRow
                  columns={[
                    { label: t("models.test.arm") },
                    { label: t("models.test.table") },
                    { label: t("models.test.entities"), number: true },
                    { label: t("models.test.rows"), number: true },
                  ]}
                />
              </thead>
              <tbody>
                {sizes.arms.map((size) => (
                  <tr key={`${size.table}/${size.arm}`}>
                    <td>
                      <PointerPill pointer={size.arm} />
                    </td>
                    <td>
                      <TableLink environment={ref.environment} dotted={size.table} />
                    </td>
                    <td className="number">{numbers.format(size.entities)}</td>
                    <td className="number">{numbers.format(size.rows)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <HiddenTables count={test.hidden_tables} />
    </section>
  );
}

/**
 * The test's history: each change with the arms before and after, the share it moved, when, and
 * by which commit and person, a page at a time.
 *
 * @param props - The model and the test.
 * @param props.modelRef - The model.
 * @param props.test - The test.
 * @returns The panel.
 */
function HistoryPanel({ modelRef: ref, test }: PanelProps): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  const load = useCallback(
    (cursor: string | null) => abTestHistory(ref, test.name, cursor),
    [ref, test.name],
  );
  const pages = useCursorPages("history", load);
  const changes = pages.items ?? [];
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <ViewList
        pages={pages}
        rowCount={changes.length}
        empty={t("models.test.noHistory")}
        region={t("models.test.historyRegion")}
        scroll="models-scroll"
        toolbar={{
          count: "models.test.historyList",
          heading: t("models.test.history"),
          headingId: heading,
        }}
        head={
          <HeadRow
            columns={[
              { label: t("models.test.change") },
              { label: t("models.test.before") },
              { label: t("models.test.after") },
              { label: t("models.test.moved"), number: true },
              { label: t("models.test.at") },
              { label: t("models.test.commit") },
              { label: t("models.test.by") },
            ]}
          />
        }
      >
        {changes.map((change) => (
          <tr key={`${change.at}/${change.change}`}>
            <td>
              <ChangeWord change={change.change} of="test" />
            </td>
            <td>
              <ArmShares arms={change.before} />
            </td>
            <td>
              <ArmShares arms={change.after} />
            </td>
            <td className="number">{shareText(t, change.moved_share)}</td>
            <td className="one-line">
              <When iso={change.at} never="" />
            </td>
            <td>
              <Commit environment={ref.environment} sha={change.commit_sha} projectVersion={null} />
            </td>
            <td>
              <Person name={change.deployed_by} />
            </td>
          </tr>
        ))}
      </ViewList>
    </section>
  );
}

/**
 * The sizes of every scoring run of the test, newest first, per run, prediction table and arm,
 * a page at a time; the tables the reader may not read are only counted.
 *
 * @param props - The model and the test.
 * @param props.modelRef - The model.
 * @param props.test - The test.
 * @returns The panel.
 */
function RunsPanel({ modelRef: ref, test }: PanelProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const heading = useId();
  const numbers = new Intl.NumberFormat(i18n.language);
  const [hidden, setHidden] = useState(0);
  const load = useCallback(
    async (cursor: string | null) => {
      const page = await abTestRuns(ref, test.name, cursor);
      setHidden(page.hiddenTables);
      return page;
    },
    [ref, test.name],
  );
  const pages = useCursorPages("runs", load);
  const runs = pages.items ?? [];
  return (
    <section className="flat-panel" aria-labelledby={heading}>
      <ViewList
        pages={pages}
        rowCount={runs.length}
        empty={t("models.test.noRuns")}
        region={t("models.test.runsRegion")}
        scroll="models-scroll"
        toolbar={{
          count: "models.test.runsList",
          heading: t("models.test.runs"),
          headingId: heading,
        }}
        head={
          <HeadRow
            columns={[
              { label: t("models.test.recorded") },
              { label: t("models.test.run") },
              { label: t("models.test.table") },
              { label: t("models.test.arm") },
              { label: t("models.test.entities"), number: true },
              { label: t("models.test.rows"), number: true },
            ]}
          />
        }
      >
        {runs.map((run) => (
          <tr key={`${run.recorded_at}/${String(run.run_id)}/${run.table}/${run.arm}`}>
            <td className="one-line">
              <When iso={run.recorded_at} never="" />
            </td>
            <td>
              <RunLink environment={ref.environment} runId={run.run_id} />
            </td>
            <td>
              <TableLink environment={ref.environment} dotted={run.table} />
            </td>
            <td>
              <PointerPill pointer={run.arm} />
            </td>
            <td className="number">{numbers.format(run.entities)}</td>
            <td className="number">{numbers.format(run.rows)}</td>
          </tr>
        ))}
      </ViewList>
      <HiddenTables count={hidden} />
    </section>
  );
}

/** Properties of {@link AbTestPage}. */
export interface AbTestPageProps {
  /** The model the address names. */
  readonly modelRef: ModelRef;
  /** The test's name. */
  readonly test: string;
}

/**
 * Reads the test, then shows its panels. A test the person may not read and one that does not
 * exist get the same words as a model, and no other read is sent for them.
 *
 * @param props - The model and the test.
 * @param props.modelRef - The model.
 * @param props.test - The test's name.
 * @returns The page.
 */
export function AbTestPage({ modelRef: ref, test: name }: AbTestPageProps): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(() => getAbTest(ref, name), [ref, name]);
  const resource = useResource(load);
  const title = t("models.test.title", { name: markedText(name) });
  const trail = modelTrail(t, ref, true);
  const test = resource.data;
  let body: JSX.Element;
  if (isRefusal(resource.failure)) {
    body = <Refused modelRef={ref} />;
  } else if (test === undefined) {
    body =
      resource.error === null ? (
        <ListSkeleton />
      ) : (
        <ReadFailed message={resource.error} onRetry={resource.reload} />
      );
  } else {
    body = (
      <div className="panel-stack">
        <p className="models-catalog">
          <Link to={`${comparePath(ref, [])}#outcomes`}>{t("models.compare.testOutcomes")}</Link>
        </p>
        <FactsPanel modelRef={ref} test={test} />
        <SizesPanel modelRef={ref} test={test} />
        <HistoryPanel modelRef={ref} test={test} />
        <RunsPanel modelRef={ref} test={test} />
      </div>
    );
  }
  return (
    <Page title={title} trail={trail}>
      {body}
    </Page>
  );
}
