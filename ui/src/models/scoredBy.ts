/**
 * The scoring runs that used a model version, from its feature drift results: the only record
 * of which version a scoring run scored, since a pointer is resolved when the run is created.
 *
 * @packageDocumentation
 */
import type { ModelDriftOut } from "../api/models";

/** One scoring run of a version and the prediction table it wrote, as its drift results tell it. */
export interface Scoring {
  /** The run; null when the server withholds its id. */
  readonly runId: string | null;
  /** The prediction table the scoring asset wrote; null when none the reader may read. */
  readonly table: string | null;
  /** The pointer the run scored the version through; null when none was recorded. */
  readonly pointer: string | null;
  /** When its newest result was judged. */
  readonly at: string;
  /** How many of its features fired for that table; one fired in several segments counts once. */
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
 * Groups a version's feature drift results into the scoring runs they came from, a row per run
 * and prediction table (a run that wrote two tables has two), newest first. A row's pointer
 * comes from any of its results that names one. The results come newest first, so when more
 * results exist than were read, the run of the last one may be only partly read: it is left out
 * rather than counted short.
 *
 * @param results - The version's drift results, newest first; prediction results are left out.
 * @param cut - Whether more results exist than these.
 * @param most - The most rows to keep; 20 by default.
 * @returns The rows.
 */
export function scoredBy(
  results: readonly ModelDriftOut[],
  cut = false,
  most = 20,
): readonly Scoring[] {
  const partial = cut ? results.at(-1)?.run_id : undefined;
  const runs = new Map<string, Gathered>();
  for (const result of results) {
    if (result.kind !== "feature" || (partial !== undefined && result.run_id === partial)) {
      continue;
    }
    const key = JSON.stringify([result.run_id, result.table]);
    let run = runs.get(key);
    if (run === undefined) {
      run = {
        runId: result.run_id,
        table: result.table,
        pointer: null,
        at: result.observed_at,
        fired: new Set(),
      };
      runs.set(key, run);
    }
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
