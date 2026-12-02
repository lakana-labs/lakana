import { describe, expect, it } from "vitest";

import { fakeServer } from "../test/server";
import {
  CHECK_HISTORY,
  CHECKS_PATH,
  HISTORY_CHECK,
  RUN_LINEAGE,
  SIGNAL_HISTORY,
  TABLE_PATH,
} from "../test/table";
import { getRunLineage, listCheckResults, listSignalHistory } from "./history";

const REF = { environment: "prod", namespace: "gold.sales", name: "fact_sales" };

describe("history", () => {
  it("reads the table's upstream run lineage one step deep", async () => {
    const server = fakeServer({
      [`GET ${TABLE_PATH}/lineage`]: { status: 200, body: RUN_LINEAGE },
    });

    expect(await getRunLineage(REF)).toEqual(RUN_LINEAGE);
    expect(server.sent[0]?.path).toBe(`${TABLE_PATH}/lineage?direction=upstream&depth=1`);
  });

  it("asks for one check's results of a table, a page at a time", async () => {
    const server = fakeServer({
      [`GET ${CHECKS_PATH}`]: { status: 200, body: CHECK_HISTORY },
    });

    expect(await listCheckResults("prod", "gold.sales.fact_sales", HISTORY_CHECK)).toEqual(
      CHECK_HISTORY,
    );
    await listCheckResults("prod", "gold.sales.fact_sales", HISTORY_CHECK, "next+page/1");
    await listCheckResults("prod", "gold.sales.fact_sales", HISTORY_CHECK, null);

    expect(server.sent.map((request) => request.path)).toEqual([
      `${CHECKS_PATH}?table=gold.sales.fact_sales&check=gold.sales.fact_sales%2Funique_sale_id&limit=50`,
      `${CHECKS_PATH}?table=gold.sales.fact_sales&check=gold.sales.fact_sales%2Funique_sale_id&limit=50&cursor=next%2Bpage%2F1`,
      `${CHECKS_PATH}?table=gold.sales.fact_sales&check=gold.sales.fact_sales%2Funique_sale_id&limit=50`,
    ]);
  });

  it("reads a table's signal history a page at a time", async () => {
    const server = fakeServer({
      [`GET ${TABLE_PATH}/health/signals`]: { status: 200, body: SIGNAL_HISTORY },
    });

    expect(await listSignalHistory(REF)).toEqual(SIGNAL_HISTORY);
    await listSignalHistory(REF, "next+page/1");
    await listSignalHistory(REF, null);

    expect(server.sent.map((request) => request.path)).toEqual([
      `${TABLE_PATH}/health/signals?limit=50`,
      `${TABLE_PATH}/health/signals?limit=50&cursor=next%2Bpage%2F1`,
      `${TABLE_PATH}/health/signals?limit=50`,
    ]);
  });
});
