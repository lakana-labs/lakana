/**
 * "If this table changes", below the lineage on the Lineage tab: everything declared that
 * depends on the table, each with why.
 *
 * @packageDocumentation
 */
import { type JSX, useId, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";

import { impactGroups } from "./impact";
import { ImpactList } from "./ImpactList";
import { useTableData } from "./TableContext";
import { useImpact } from "./useImpact";
import "./impactStrings";

/**
 * A flat panel whose heading counts what depends on the table that the reader may see ("the
 * first N" while the server has more), and the impact list under it. It reads on its own, so it
 * shows whatever the lineage above it answered, and a failed read here says why in the panel.
 * The heading takes the focus when Show more or Try again leaves the list nothing to focus.
 *
 * @returns The panel.
 */
export function ImpactPanel(): JSX.Element {
  const { t } = useTranslation();
  const { ref, table } = useTableData();
  const read = useImpact(ref.environment, `table:${table.uuid}`);
  const heading = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const { nodes, more } = read;
  const count = useMemo(() => {
    if (nodes === undefined) {
      return null;
    }
    const groups = impactGroups(nodes);
    return groups.sure.length + groups.mayUse.length;
  }, [nodes]);
  let title = t("table.impact.title");
  if (count !== null) {
    title = more ? t("table.impact.headingFirst", { count }) : t("table.impact.heading", { count });
  }
  return (
    <section className="flat-panel impact-panel" aria-labelledby={heading}>
      <h2 className="block-heading" id={heading} tabIndex={-1} ref={headingRef}>
        {title}
      </h2>
      <ImpactList read={read} environment={ref.environment} subject="table" heading={headingRef} />
    </section>
  );
}
