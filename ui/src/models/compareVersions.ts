/**
 * Versions side by side: their metrics and params as rows, one column per version, and the
 * versions an address names.
 *
 * @packageDocumentation
 */
import type { ModelVersionOut } from "../api/models";

/** The fewest versions the Compare page puts side by side. */
export const MIN_COMPARED = 2;

/** The most versions the Compare page puts side by side. */
export const MAX_COMPARED = 5;

/** The largest version number the server takes, as its routes bound it. */
const MAX_VERSION = 2 ** 31 - 1;

/** The versions' metrics and params, one value per version, in the versions' order. */
export interface VersionColumns {
  /** The versions' numbers, one per column. */
  readonly versions: readonly number[];
  /** Each metric with its value per version; null where a version did not log it. */
  readonly metrics: readonly { name: string; values: readonly (number | null)[] }[];
  /** Each param with its value per version as text, and whether the values differ. */
  readonly params: readonly {
    name: string;
    values: readonly (string | null)[];
    differs: boolean;
  }[];
}

/**
 * The names of a record's entries in first-seen order over every version.
 *
 * @param records - One record per version.
 * @returns The names, each once.
 */
function namesOf(records: readonly Readonly<Record<string, unknown>>[]): string[] {
  const names = new Set<string>();
  for (const record of records) {
    for (const name of Object.keys(record)) {
      names.add(name);
    }
  }
  return [...names];
}

/**
 * Puts versions side by side: every metric and param any of them logged, in the order first
 * seen, a missing one as null. A param differs when its values (a missing one included) are not
 * all the same.
 *
 * @param versions - The versions, in the columns' order.
 * @returns The columns.
 */
export function sideBySide(versions: readonly ModelVersionOut[]): VersionColumns {
  const metrics = namesOf(versions.map((version) => version.metrics)).map((name) => ({
    name,
    values: versions.map((version) =>
      Object.hasOwn(version.metrics, name) ? (version.metrics[name] ?? null) : null,
    ),
  }));
  const params = namesOf(versions.map((version) => version.params)).map((name) => {
    const values = versions.map((version) =>
      Object.hasOwn(version.params, name) ? String(version.params[name]) : null,
    );
    return { name, values, differs: new Set(values).size > 1 };
  });
  return { versions: versions.map((version) => version.version), metrics, params };
}

/**
 * The versions an address's `versions` names: comma-separated positive numbers, each kept once
 * in its first place.
 *
 * @param text - The parameter's value.
 * @returns The numbers, or null when the text is not such a list.
 */
export function parseVersions(text: string): number[] | null {
  const numbers: number[] = [];
  for (const part of text.split(",")) {
    if (!/^[1-9]\d*$/u.test(part)) {
      return null;
    }
    const number = Number(part);
    if (number > MAX_VERSION) {
      return null;
    }
    if (!numbers.includes(number)) {
      numbers.push(number);
    }
  }
  return numbers;
}
