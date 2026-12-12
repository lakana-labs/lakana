import { describe, expect, it } from "vitest";

import { aDriftResult, EARLIER_RUN, NEWEST_RUN } from "../test/models";
import { scoredBy } from "./scoredBy";

describe("the scoring runs of a version", () => {
  it("groups a version's feature drift into its scoring runs, newest first", () => {
    const results = [
      aDriftResult({ run_id: EARLIER_RUN, observed_at: "2026-12-10T05:00:00Z", state: "fired" }),
      aDriftResult({ column: "plan", state: "fired", table: null }),
      aDriftResult({ column: "monthly_spend", state: "fired" }),
      aDriftResult({ kind: "prediction", column: "score", state: "fired" }),
      aDriftResult({
        run_id: EARLIER_RUN,
        column: "plan",
        observed_at: "2026-12-10T05:01:00Z",
        pointer: null,
        table: null,
      }),
      aDriftResult(),
    ];

    expect(scoredBy(results)).toEqual([
      {
        runId: NEWEST_RUN,
        table: "gold.churn_scores",
        pointer: "champion",
        at: "2026-12-11T05:00:00Z",
        fired: 2,
      },
      {
        runId: EARLIER_RUN,
        table: "gold.churn_scores",
        pointer: "champion",
        at: "2026-12-10T05:01:00Z",
        fired: 1,
      },
    ]);
  });

  it("counts a column that fired in several segments once", () => {
    const results = [
      aDriftResult({ state: "fired", segment: { horizon: 1 } }),
      aDriftResult({ state: "fired", segment: { horizon: 2 } }),
    ];

    expect(scoredBy(results)[0]?.fired).toBe(1);
  });

  it("keeps 20 runs", () => {
    const results = Array.from({ length: 25 }, (_, index) =>
      aDriftResult({
        run_id: `run-${String(index).padStart(2, "0")}`,
        observed_at: `2026-12-${String(index + 1).padStart(2, "0")}T05:00:00Z`,
      }),
    );

    const runs = scoredBy(results);

    expect(runs).toHaveLength(20);
    expect(runs[0]?.runId).toBe("run-24");
    expect(runs.at(-1)?.runId).toBe("run-05");
    expect(scoredBy(results, 3)).toHaveLength(3);
  });

  it("keeps the results of a run whose id is withheld together", () => {
    const results = [
      aDriftResult({ run_id: null }),
      aDriftResult({ run_id: null, column: "plan" }),
    ];

    expect(scoredBy(results)).toEqual([expect.objectContaining({ runId: null, fired: 0 })]);
  });
});
