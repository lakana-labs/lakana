/**
 * The Models area's screen, loaded on demand: the models of an environment, a model's page with
 * its tabs, a version's page and an A/B test's page. The area only reads: pointers, tests and
 * models change by commit and deploy.
 *
 * @packageDocumentation
 */
import { type JSX, lazy, Suspense, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { Route, Routes, useParams } from "react-router";

import type { ModelRef } from "../api/models";
import { NotFound } from "../shell/NotFound";
import { AbTestPage } from "./AbTestPage";
import { ModelList } from "./ModelList";
import { ModelPage } from "./ModelPage";
import {
  AB_TEST_ROUTE,
  COMPARE_ROUTE,
  MODEL_ROUTE,
  type ModelTab,
  modelRefOf,
  paramOf,
  VERSION_ROUTE,
  type VersionTab,
} from "./paths";
import { VERSION_TABS } from "./versionTabs";

// A version's page loads when one is first opened: its Overview lists the version's files as the
// Catalog does, which the list and a model's page do not need.
const VersionPage = lazy(async () => ({ default: (await import("./VersionPage")).VersionPage }));
// The Compare page loads when it is first opened: its outcome tables read rows with the preview.
const ComparePage = lazy(async () => ({ default: (await import("./ComparePage")).ComparePage }));

/**
 * The model the address names, the same object while the address names the same model, so the
 * reads keyed by it are not sent again on every render.
 *
 * @returns The model.
 */
function useModelRef(): ModelRef {
  const { environment, namespace, name } = modelRefOf(useParams());
  return useMemo(() => ({ environment, namespace, name }), [environment, namespace, name]);
}

/** The tabs below a model's own address; Overview is the address itself. */
const TABS_BELOW: readonly string[] = ["versions", "ab-tests"] satisfies readonly ModelTab[];

/**
 * Renders a model's page on the tab the address names, afresh for each model but not for each
 * tab, so a change of tab reads the model no second time; an address below the model that is no
 * tab shows the not-found state.
 *
 * @returns The page.
 */
function Model(): JSX.Element {
  const ref = useModelRef();
  const below = useParams()["tab"];
  if (below !== undefined && !TABS_BELOW.includes(below)) {
    return <NotFound />;
  }
  const tab = (below ?? "overview") as ModelTab;
  return (
    <ModelPage key={`${ref.environment}/${ref.namespace}/${ref.name}`} modelRef={ref} tab={tab} />
  );
}

/**
 * Renders a version's page on the tab the address names, afresh for each version but not for
 * each tab; an address below the version that is no tab shows the not-found state.
 *
 * @returns The page.
 */
function Version(): JSX.Element {
  const { t } = useTranslation();
  const ref = useModelRef();
  const params = useParams();
  const version = paramOf(params, "version");
  const below = params["tab"];
  const tab = VERSION_TABS.find((each) => each !== "overview" && each === below);
  if (below !== undefined && tab === undefined) {
    return <NotFound />;
  }
  return (
    <Suspense fallback={<p role="status">{t("models.version.loadingPage")}</p>}>
      <VersionPage
        key={`${ref.environment}/${ref.namespace}/${ref.name}/${version}`}
        modelRef={ref}
        version={version}
        tab={tab ?? ("overview" satisfies VersionTab)}
      />
    </Suspense>
  );
}

/**
 * Renders an A/B test's page, afresh for each test.
 *
 * @returns The page.
 */
function AbTest(): JSX.Element {
  const ref = useModelRef();
  const test = paramOf(useParams(), "test");
  return (
    <AbTestPage
      key={`${ref.environment}/${ref.namespace}/${ref.name}/${test}`}
      modelRef={ref}
      test={test}
    />
  );
}

/**
 * Renders a model's Compare page, afresh for each model.
 *
 * @returns The page.
 */
function Compare(): JSX.Element {
  const { t } = useTranslation();
  const ref = useModelRef();
  return (
    <Suspense fallback={<p role="status">{t("models.compare.loadingPage")}</p>}>
      <ComparePage key={`${ref.environment}/${ref.namespace}/${ref.name}`} modelRef={ref} />
    </Suspense>
  );
}

/**
 * The Models screen: the list at `/models`, a model's Overview at
 * `/models/{environment}/{namespace}/{name}` with its Versions and A/B tests tabs below it, a
 * version at `…/versions/{version}` with its Training data, Lineage and Drift tabs below it, a test at `…/ab-tests/{test}`, Compare at
 * `…/compare`, and the not-found state for every other address.
 *
 * @returns The place the address names.
 */
export function AreaScreen(): JSX.Element {
  return (
    <div className="models-area">
      <Routes>
        <Route index element={<ModelList />} />
        <Route path={`${MODEL_ROUTE}/:tab?`} element={<Model />} />
        <Route path={`${VERSION_ROUTE}/:tab?`} element={<Version />} />
        <Route path={AB_TEST_ROUTE} element={<AbTest />} />
        <Route path={COMPARE_ROUTE} element={<Compare />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </div>
  );
}
