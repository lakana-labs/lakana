/**
 * A model's A/B tests tab: every test, the newest started first, each with its state, its arms
 * and shares, and when it started and ended.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { listAbTests, type ModelRef } from "../api/models";
import { openFromCell, When } from "../catalog/cells";
import { useCursorPages } from "../catalog/views/useCursorPages";
import { ViewList } from "../catalog/views/ViewList";
import { markedText, VisibleText } from "../shell/VisibleText";
import { ArmShares, HeadRow } from "./frame";
import { abTestPath } from "./paths";
import { TestStatus } from "./words";
import "./modelStrings";

/**
 * Renders the tests with Show more while the server has another page; each row opens its test.
 *
 * @param props - The model.
 * @param props.modelRef - The model.
 * @returns The tab.
 */
export function AbTestsTab({ modelRef: ref }: { readonly modelRef: ModelRef }): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback((cursor: string | null) => listAbTests(ref, cursor), [ref]);
  const pages = useCursorPages("ab-tests", load);
  const tests = pages.items ?? [];
  return (
    <ViewList
      pages={pages}
      rowCount={tests.length}
      empty={t("models.tests.none", { environment: markedText(ref.environment) })}
      region={t("models.tests.region")}
      rowsOpen
      scroll="models-scroll"
      toolbar={{ count: "models.tests" }}
      head={
        <HeadRow
          open
          columns={[
            { label: t("models.tests.name") },
            { label: t("models.tests.status") },
            { label: t("models.tests.arms") },
            { label: t("models.tests.started") },
            { label: t("models.tests.ended") },
          ]}
        />
      }
    >
      {tests.map((test) => (
        // Cells with hover text sit above the row's link overlay so the pointer reaches them; a
        // plain click on one is handed to the link. The keyboard has the link.
        <tr key={test.name} onClick={openFromCell}>
          <td>
            <Link className="row-name" to={abTestPath(ref, test.name)}>
              <VisibleText text={test.name} name />
            </Link>
          </td>
          <td>
            <TestStatus status={test.status} />
          </td>
          <td>
            <ArmShares arms={test.arms} />
          </td>
          <td className="one-line">
            <When iso={test.started_at} never="" />
          </td>
          <td className="one-line">
            <When iso={test.ended_at} never={t("models.tests.notEnded")} />
          </td>
          <td>
            <span className="chevron" aria-hidden="true">
              ›
            </span>
          </td>
        </tr>
      ))}
    </ViewList>
  );
}
