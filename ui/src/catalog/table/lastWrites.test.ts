import { describe, expect, it } from "vitest";

import type { RunLineageOut } from "../../api/history";
import { lastWrites } from "./lastWrites";

/** The fact table's id, and the ids of what fed it. */
const ROOT_ID = "6f1c2a7e-0b3d-4e59-9a14-2c8d5e7f9b01";
const STG_ID = "1d4e8b2f-7a6c-4f03-8e95-b3c1d2a4f650";
const PG_ID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d";
const RAW_ID = "3c5e7a9b-1d2f-4a6c-8e0b-2d4f6a8c0e1a";

const RUN = "4b6d8f0a-2c4e-4a6b-8d0f-1a3c5e7b9d2f";

/** What fed the fact table, and an edge one step further up that is not this table's. */
const ANSWER: RunLineageOut = {
  root_id: ROOT_ID,
  nodes: [
    { id: ROOT_ID, name: "gold.sales.fact_sales", kind: "TABLE", dropped: false },
    { id: STG_ID, name: "staging.stg_sales", kind: "TABLE", dropped: false },
    {
      id: PG_ID,
      name: "pg-sales",
      kind: "CONNECTION",
      dropped: false,
      connection_kind: "postgresql",
    },
    { id: RAW_ID, name: "bronze.sales_raw", kind: "TABLE", dropped: false },
  ],
  edges: [
    {
      source_id: STG_ID,
      target_id: ROOT_ID,
      query_run_id: "7e9a1c3b-5d7f-4b2d-9e1a-3c5e7a9b1d3f",
      run_id: RUN,
      created_at: "2026-11-30T06:00:00Z",
    },
    {
      source_id: PG_ID,
      target_id: ROOT_ID,
      query_run_id: null,
      created_at: "2026-11-30T05:00:00Z",
    },
    {
      source_id: RAW_ID,
      target_id: STG_ID,
      query_run_id: null,
      run_id: null,
      created_at: "2026-11-29T05:00:00Z",
    },
  ],
  hidden_nodes: 0,
  truncated: false,
};

describe("lastWrites", () => {
  it("keys each input of the table by its graph id with its time and run", () => {
    expect(lastWrites(ANSWER)).toEqual(
      new Map([
        [`table:${STG_ID}`, { at: "2026-11-30T06:00:00Z", runId: RUN }],
        ["connection:pg-sales", { at: "2026-11-30T05:00:00Z", runId: null }],
      ]),
    );
  });

  it("leaves out an edge whose source the answer does not name", () => {
    const answer: RunLineageOut = {
      ...ANSWER,
      nodes: ANSWER.nodes.filter((node) => node.id !== PG_ID),
    };

    expect([...lastWrites(answer).keys()]).toEqual([`table:${STG_ID}`]);
  });
});
