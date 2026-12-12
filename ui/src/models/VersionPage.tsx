/**
 * A model version's page: its name, the warning for a version that runs code when loaded, and
 * its tabs (Overview, Training data, Lineage, Drift).
 *
 * @packageDocumentation
 */
import "./models.css";

import { type JSX, lazy, type ReactNode, Suspense, useCallback } from "react";
import { useTranslation } from "react-i18next";

import { getModelVersion, type ModelRef } from "../api/models";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { NotFound } from "../shell/NotFound";
import { Page } from "../shell/Page";
import { SectionTabs } from "../shell/SectionTabs";
import { useResource } from "../shell/useResource";
import { isRefusal, modelTrail, Refused } from "./frame";
import { versionPath, type VersionTab } from "./paths";
import { VersionOverview } from "./VersionOverview";
import { RunsCodePill } from "./words";
import "./modelStrings";

// The tabs past Overview load when one is first opened: the profile view, the lineage drawing
// and the Health tab's words stay out of the area's chunk.
const TrainingTab = lazy(async () => ({ default: (await import("./TrainingTab")).TrainingTab }));
const VersionLineageTab = lazy(async () => ({
  default: (await import("./VersionLineageTab")).VersionLineageTab,
}));
const DriftTab = lazy(async () => ({ default: (await import("./DriftTab")).DriftTab }));

/**
 * A tab that loads on demand, with a sentence while its code arrives.
 *
 * @param props - The tab.
 * @param props.children - The tab.
 * @returns The tab, or the sentence.
 */
function OnDemand({ children }: { readonly children: ReactNode }): JSX.Element {
  const { t } = useTranslation();
  return (
    <Suspense fallback={<p role="status">{t("models.version.loadingTab")}</p>}>{children}</Suspense>
  );
}

/** The largest version number the server takes, as its routes bound it. */
const MAX_VERSION = 2 ** 31 - 1;

/** The tabs of a version's page, in the order they are shown. */
export const VERSION_TABS: readonly VersionTab[] = ["overview", "training", "lineage", "drift"];

/**
 * The version an address names: a positive number, or `current`.
 *
 * @param text - The address's part.
 * @returns The version, or null for anything else.
 */
function versionOf(text: string): number | "current" | null {
  if (text === "current") {
    return "current";
  }
  if (!/^[1-9]\d*$/u.test(text)) {
    return null;
  }
  const number = Number(text);
  return number <= MAX_VERSION ? number : null;
}

/** Properties of {@link VersionPage}. */
export interface VersionPageProps {
  /** The model the address names. */
  readonly modelRef: ModelRef;
  /** The version as the address names it: a number, or `current`. */
  readonly version: string;
  /** The tab the address names. */
  readonly tab: VersionTab;
}

/**
 * Reads the version, then shows its tabs. An address that names no version is not found
 * without a read; a version the person may not read and one that does not exist get the same
 * words as a model, and no other read is sent for them.
 *
 * @param props - The model, the version and the tab.
 * @param props.modelRef - The model.
 * @param props.version - The version as the address names it.
 * @param props.tab - The tab.
 * @returns The page.
 */
export function VersionPage({ modelRef: ref, version: text, tab }: VersionPageProps): JSX.Element {
  const number = versionOf(text);
  return number === null ? <NotFound /> : <VersionRead modelRef={ref} version={number} tab={tab} />;
}

/**
 * Reads one version and renders its page. The tabs keep the address's own way of naming the
 * version, so `current` stays `current` from tab to tab and the version is read once.
 *
 * @param props - The model, the version and the tab.
 * @param props.modelRef - The model.
 * @param props.version - The version's number, or `current`.
 * @param props.tab - The tab.
 * @returns The page.
 */
function VersionRead({
  modelRef: ref,
  version: number,
  tab,
}: {
  readonly modelRef: ModelRef;
  readonly version: number | "current";
  readonly tab: VersionTab;
}): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(() => getModelVersion(ref, number), [ref, number]);
  const resource = useResource(load);
  const version = resource.data;
  const title = t("models.version.title", {
    version: version === undefined ? String(number) : String(version.version),
  });
  const trail = modelTrail(t, ref, true);
  if (isRefusal(resource.failure)) {
    return (
      <Page title={title} trail={trail}>
        <Refused modelRef={ref} />
      </Page>
    );
  }
  if (version === undefined) {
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
      {version.runs_code && (
        <p className="step-warning models-runs-code-note">
          <RunsCodePill /> {t("models.words.runsCodeSentence")}
        </p>
      )}
      <SectionTabs
        label={t("models.version.tabsLabel")}
        tabs={VERSION_TABS.map((each) => ({
          to: versionPath(ref, number, each),
          label: t(`models.version.tabs.${each}`),
        }))}
      />
      {tab === "overview" && <VersionOverview modelRef={ref} version={version} />}
      {tab === "training" && (
        <OnDemand>
          <TrainingTab modelRef={ref} version={version} />
        </OnDemand>
      )}
      {tab === "lineage" && (
        <OnDemand>
          <VersionLineageTab modelRef={ref} version={version} />
        </OnDemand>
      )}
      {tab === "drift" && (
        <OnDemand>
          <DriftTab modelRef={ref} version={version} />
        </OnDemand>
      )}
    </Page>
  );
}
