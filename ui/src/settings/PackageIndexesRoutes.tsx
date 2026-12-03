/**
 * Settings › Package indexes and the pages below it: the list and each index's page.
 *
 * @remarks
 * Adding an index is a dialog of the list, so no address below the list is taken by it.
 * @packageDocumentation
 */
import { type JSX, lazy, Suspense } from "react";
import { useTranslation } from "react-i18next";
import { Route, Routes, useParams } from "react-router";

import { NotFound } from "../shell/NotFound";
import { FocusIfLost } from "./FocusIfLost";
import { PackageIndexesPlace } from "./PackageIndexesPlace";

// An index's page loads on its own, so Package indexes stays small.
const PackageIndexPage = lazy(async () => ({
  default: (await import("./PackageIndexPage")).PackageIndexPage,
}));

/**
 * An index's page, named by the address; a page of another name starts afresh.
 *
 * @returns The page.
 */
function PackageIndexRoute(): JSX.Element {
  const { t } = useTranslation();
  const name = useParams()["name"] as string;
  return (
    <Suspense fallback={<p className="step-status">{t("session.loading")}</p>}>
      <PackageIndexPage key={name} name={name} />
      <FocusIfLost />
    </Suspense>
  );
}

/**
 * Renders the address below `/settings/package-indexes`: the list at its root and an index's
 * page at its name.
 *
 * @returns The page.
 */
export function PackageIndexesRoutes(): JSX.Element {
  return (
    <Routes>
      <Route index element={<PackageIndexesPlace />} />
      <Route path=":name" element={<PackageIndexRoute />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
