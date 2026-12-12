/**
 * The scoring runs that used a model version, from its feature drift results: the only record
 * of which version a scoring run scored, since a pointer is resolved when the run is created.
 *
 * @packageDocumentation
 */
import type { ModelDriftOut } from "../api/models";

/** One scoring run of a version, as its drift results tell it. */
export interface Scoring {
  /** The run; null when the server withholds its id. */
  readonly runId: string | null;
  /** The prediction table the scoring asset writes; null when none the reader may read. */
  readonly table: string | null;
  /** The pointer the run scored the version through; null when none was recorded. */
  readonly pointer: string | null;
  /** When its newest result was judged. */
  readonly at: string;
  /** How many of its features fired; a feature fired in several segments counts once. */
  readonly fired: number;
}

/** A run being gathered: its newest time, and the features that fired. */
interface Gathered {
  runId: string | null;
  table: string | null;
  pointer: string | null;
  at: string;
  fired: Set<string>;
}

/**
 * Groups a version's feature drift results into the scoring runs they came from, newest first.
 * A run's prediction table and pointer come from any of its results that names one.
 *
 * @param results - The version's drift results; prediction results are left out.
 * @param most - The most runs to keep; 20 by default.
 * @returns The runs.
 */
export function scoredBy(results: readonly ModelDriftOut[], most = 20): readonly Scoring[] {
  const runs = new Map<string | null, Gathered>();
  for (const result of results) {
    if (result.kind !== "feature") {
      continue;
    }
    let run = runs.get(result.run_id);
    if (run === undefined) {
      run = {
        runId: result.run_id,
        table: null,
        pointer: null,
        at: result.observed_at,
        fired: new Set(),
      };
      runs.set(result.run_id, run);
    }
    run.table ??= result.table;
    run.pointer ??= result.pointer;
    if (Date.parse(result.observed_at) > Date.parse(run.at)) {
      run.at = result.observed_at;
    }
    if (result.state === "fired") {
      run.fired.add(result.column);
    }
  }
  return [...runs.values()]
    .sort((a, b) => Date.parse(b.at) - Date.parse(a.at))
    .slice(0, most)
    .map((run) => ({ ...run, fired: run.fired.size }));
}
