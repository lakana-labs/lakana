/**
 * The environment the page the person is on is about, read from its address.
 *
 * @packageDocumentation
 */

/**
 * The segment after `area` that names an environment, when the address has at least `needs`
 * segments after the area and the one at `then` (if given) is one of `kinds`.
 *
 * @param segments - The decoded path's segments.
 * @param area - The first segment.
 * @param needs - How many segments must follow the area.
 * @param kinds - The words the segment after the environment may be; any when undefined.
 * @returns The environment, or null.
 */
function after(
  segments: readonly string[],
  area: string,
  needs: number,
  kinds?: readonly string[],
): string | null {
  if (segments[0] !== area || segments.length < needs + 1) {
    return null;
  }
  if (kinds !== undefined && !kinds.includes(segments[2] as string)) {
    return null;
  }
  return segments[1] as string;
}

/**
 * The environment of the current page: `?env=`, `?environment=`, else the one an address of a
 * table, job, query, connection, model or environment names.
 *
 * @param pathname - The address's path.
 * @param search - The address's query, with its `?`.
 * @returns The environment; null when the page names none.
 */
export function currentEnvironment(pathname: string, search: string): string | null {
  const query = new URLSearchParams(search);
  for (const name of ["env", "environment"]) {
    const value = query.get(name);
    if (value !== null && value !== "") {
      return value;
    }
  }
  let segments: string[];
  try {
    segments = pathname
      .split("/")
      .filter((segment) => segment !== "")
      .map((segment) => decodeURIComponent(segment));
  } catch {
    return null;
  }
  return (
    after(segments, "catalog", 3) ??
    after(segments, "jobs", 3, ["job", "runs", "versions"]) ??
    after(segments, "queries", 3, ["runs", "saved"]) ??
    after(segments, "connections", 2) ??
    after(segments, "models", 3) ??
    (segments[0] === "settings" && segments[1] === "environments" && segments.length > 2
      ? (segments[2] as string)
      : null)
  );
}
