import { describe, expect, it } from "vitest";

import { fakeServer } from "../test/server";
import { TABLE_PATH } from "../test/table";
import { getTableProfile, listTableProfiles } from "./profiles";

const REF = { environment: "prod", namespace: "gold.sales", name: "fact_sales" };

/** A snapshot id past the integers a JavaScript number holds exactly, as Iceberg makes them. */
const SNAPSHOT = "4589123456789012345";

/**
 * An answer whose body is the JSON text as written, so a test can send what `JSON.stringify`
 * of a number would round.
 *
 * @param text - The body.
 * @returns The answer.
 */
function raw(text: string): { status: number; blob: Blob } {
  return { status: 200, blob: new Blob([text], { type: "application/json" }) };
}

describe("profiles", () => {
  it("lists a table's profiles a page at a time, keeping each snapshot id whole", async () => {
    const server = fakeServer({
      [`GET ${TABLE_PATH}/profiles`]: raw(
        `{"items":[{"snapshot_id":"${SNAPSHOT}","profiled_at":"2026-11-12T06:06:00Z","rows":1200,"sampled":null,"reference":false,"columns":null},{"snapshot_id":null,"profiled_at":"2026-11-11T06:06:00Z","rows":null,"sampled":null,"reference":true,"columns":null}],"next_cursor":"next+page/1"}`,
      ),
    });

    const page = await listTableProfiles(REF);
    await listTableProfiles(REF, "next+page/1");
    await listTableProfiles(REF, null);

    expect(page).toEqual({
      items: [
        {
          snapshot_id: SNAPSHOT,
          profiled_at: "2026-11-12T06:06:00Z",
          rows: 1200,
          sampled: null,
          reference: false,
          columns: null,
        },
        {
          snapshot_id: null,
          profiled_at: "2026-11-11T06:06:00Z",
          rows: null,
          sampled: null,
          reference: true,
          columns: null,
        },
      ],
      next_cursor: "next+page/1",
    });
    expect(server.sent.map((request) => request.path)).toEqual([
      `${TABLE_PATH}/profiles?limit=50`,
      `${TABLE_PATH}/profiles?limit=50&cursor=next%2Bpage%2F1`,
      `${TABLE_PATH}/profiles?limit=50`,
    ]);
  });

  it("reads one snapshot's profile by its whole id", async () => {
    const server = fakeServer({
      [`GET ${TABLE_PATH}/profiles/${SNAPSHOT}`]: raw(
        `{"snapshot_id":"${SNAPSHOT}","profiled_at":"2026-11-12T06:06:00Z","rows":1200,"sampled":1000,"reference":false,"columns":[{"name":"amount","kind":"number","rows":1200,"nulls":3,"counts_only":false,"quantiles":[1.5],"mean":42.1,"top":null,"other":null,"distinct":800,"values_hidden":false}]}`,
      ),
    });

    const profile = await getTableProfile(REF, SNAPSHOT);

    expect(profile.snapshot_id).toBe(SNAPSHOT);
    expect(profile.columns?.[0]).toEqual({
      name: "amount",
      kind: "number",
      rows: 1200,
      nulls: 3,
      counts_only: false,
      quantiles: [1.5],
      mean: 42.1,
      top: null,
      other: null,
      distinct: 800,
      values_hidden: false,
    });
    expect(server.sent.map((request) => request.path)).toEqual([
      `${TABLE_PATH}/profiles/${SNAPSHOT}`,
    ]);
  });
});
