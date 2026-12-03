/**
 * The Catalog area's screen, loaded on demand.
 *
 * @packageDocumentation
 */
import { type JSX, lazy, Suspense } from "react";
import { useTranslation } from "react-i18next";
import { Route, Routes, useParams, useSearchParams } from "react-router";

import { FocusIfLost } from "../settings/FocusIfLost";
import { NotFound } from "../shell/NotFound";
import { CatalogList } from "./CatalogList";
import { TableRoute } from "./table/TableRoute";

// A term's page and its strings load only when one is opened.
const TermPage = lazy(() => import("./glossary/TermPage"));

/**
 * A term's page, named by the address (`/catalog/glossary/{key}?env={environment}`); a page of
 * another term or environment starts afresh, and an address without an environment is not found.
 *
 * @returns The page.
 */
function TermRoute(): JSX.Element {
  const { t } = useTranslation();
  const key = useParams()["key"] as string;
  const environment = useSearchParams()[0].get("env");
  if (environment === null || environment === "") {
    return <NotFound />;
  }
  return (
    <Suspense fallback={<p className="step-status">{t("session.loading")}</p>}>
      <TermPage key={`${environment}\u0000${key}`} environment={environment} termKey={key} />
      <FocusIfLost />
    </Suspense>
  );
}

/**
 * The Catalog's screen, loaded on demand: the list at `/catalog`, a glossary term's page at
 * `/catalog/glossary/{key}`, a table's page at `/catalog/{environment}/{namespace}/{table}` (and
 * its tabs below), and the not-found state for every other address.
 *
 * @returns The place the address names.
 */
export function AreaScreen(): JSX.Element {
  return (
    <Routes>
      <Route index element={<CatalogList />} />
      <Route path="glossary/:key" element={<TermRoute />} />
      <Route path=":env/:namespace/:table/*" element={<TableRoute />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
