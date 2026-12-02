import { describe, expect, it } from "vitest";

import { fakeServer } from "../test/server";
import { IMPACT, IMPACT_PATH, TABLE } from "../test/table";
import { getImpact } from "./graph";

describe("graph", () => {
  it("asks for the impact of a node, with the cursor of the next page", async () => {
    const server = fakeServer({ [`GET ${IMPACT_PATH}`]: { status: 200, body: IMPACT } });
    const node = `table:${TABLE.uuid}`;

    expect(await getImpact("prod", node)).toEqual(IMPACT);
    await getImpact("prod", node, "c2");

    expect(server.sent.map((request) => request.path)).toEqual([
      `${IMPACT_PATH}?node=table%3A${TABLE.uuid}`,
      `${IMPACT_PATH}?node=table%3A${TABLE.uuid}&cursor=c2`,
    ]);
  });
});
