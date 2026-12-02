import { describe, expect, it } from "vitest";

import { fakeServer } from "../test/server";
import { RUN_LINEAGE, TABLE_PATH } from "../test/table";
import { getRunLineage } from "./history";

const REF = { environment: "prod", namespace: "gold.sales", name: "fact_sales" };

describe("history", () => {
  it("reads the table's upstream run lineage one step deep", async () => {
    const server = fakeServer({
      [`GET ${TABLE_PATH}/lineage`]: { status: 200, body: RUN_LINEAGE },
    });

    expect(await getRunLineage(REF)).toEqual(RUN_LINEAGE);
    expect(server.sent[0]?.path).toBe(`${TABLE_PATH}/lineage?direction=upstream&depth=1`);
  });
});
