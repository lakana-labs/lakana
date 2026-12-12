/**
 * A model's page: its name, where its files are kept, and its tabs (Overview, Versions, A/B
 * tests).
 *
 * @packageDocumentation
 */
import "./models.css";

import { type JSX, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { getModel, type ModelRef } from "../api/models";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { tablePath } from "../catalog/paths";
import { ReadFailed } from "../catalog/ReadFailed";
import { Page } from "../shell/Page";
import { SectionTabs } from "../shell/SectionTabs";
import { useResource } from "../shell/useResource";
import { AbTestsTab } from "./AbTestsTab";
import { isRefusal, modelTitle, modelTrail, Refused } from "./frame";
import { ModelOverview } from "./ModelOverview";
import { type ModelTab, modelPath } from "./paths";
import { VersionsTab } from "./VersionsTab";
import "./modelStrings";

/** The tabs of a model's page, in the order they are shown. */
const TABS: readonly ModelTab[] = ["overview", "versions", "ab-tests"];

/** Properties of {@link ModelPage}. */
export interface ModelPageProps {
  /** The model the address names. */
  readonly modelRef: ModelRef;
  /** The tab the address names. */
  readonly tab: ModelTab;
}

/**
 * Reads the model, then shows its tabs. A model the person may not read and one that does not
 * exist get the same words, and no other read is sent for them.
 *
 * @param props - The model and the tab.
 * @param props.modelRef - The model.
 * @param props.tab - The tab.
 * @returns The page.
 */
export function ModelPage({ modelRef: ref, tab }: ModelPageProps): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(() => getModel(ref), [ref]);
  const resource = useResource(load);
  const title = modelTitle(ref);
  const trail = modelTrail(t, ref, false);
  const model = resource.data;
  if (isRefusal(resource.failure)) {
    return (
      <Page title={title} trail={trail}>
        <Refused modelRef={ref} />
      </Page>
    );
  }
  if (model === undefined) {
    return (
      <Page title={title} trail={trail}>
        {resource.error === null ? (
          <ListSkeleton />
        ) : (
          <ReadFailed message={resource.error} onRetry={resource.reload} />
        )}
      </Page>
    );
  }
  return (
    <Page title={title} trail={trail}>
      <p className="models-catalog">
        {t("models.page.catalog")}{" "}
        <Link to={tablePath(ref.environment, ref.namespace, ref.name)}>
          {t("models.page.openCatalog", { name: title })}
        </Link>
      </p>
      <SectionTabs
        label={t("models.page.tabsLabel")}
        tabs={TABS.map((each) => ({
          to: modelPath(ref, each),
          label: t(`models.page.tabs.${each}`),
        }))}
      />
      {tab === "overview" && <ModelOverview modelRef={ref} model={model} />}
      {tab === "versions" && <VersionsTab modelRef={ref} />}
      {tab === "ab-tests" && <AbTestsTab modelRef={ref} />}
    </Page>
  );
}
