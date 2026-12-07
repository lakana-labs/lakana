// Every set of values in an answer is open (#964, docs/site/reference/stability.md, "Open lists"):
// a value a newer server adds must show by its code, never as a translation key, an empty glyph
// or a crash. The two lookups that break on such a value are a translation key built from a value
// (t(`jobs.trigger.${x}`)) and an UPPER_CASE map indexed by one (KINDS[row.state]). This ratchet
// counts both per file of src/ and fails when a file gains one: route the value through
// `statusOf` (src/status/status.ts), `wordFor` (src/i18n/serverWord.ts) or an `Object.hasOwn`
// check, which the count leaves out. A lookup of the interface's own values (a tab, an area, a
// step of a form) is safe; add it to the baseline with `UPDATE_OPEN_VALUES=1` and say why in the
// pull request. A count that falls must be lowered the same way, so the baseline stays exact.
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const UI = join(dirname(fileURLToPath(import.meta.url)), "..");
const SRC = join(UI, "src");
const BASELINE = join(UI, "scripts", "open-values-baseline.json");

/** A translation key built from a value: t(`prefix.${value}`). */
const TEMPLATE_KEY = /\bt\(\s*`[^`]*\$\{/g;
/** An UPPER_CASE map indexed by a variable or a field: KINDS[row.state], PLACES[kind]. */
const MAP_INDEX = /\b[A-Z][A-Z0-9_]+\[\s*[A-Za-z_$][\w$]*(?:\??\.[\w$]+)*\s*\]/g;
/** A line that routes the value through a fallback. */
const GUARDED = /statusOf\(|wordFor\(|Object\.hasOwn\(/;

/**
 * Every source file of the interface, tests left out.
 *
 * @param dir - The directory to walk.
 * @returns The files' paths.
 */
function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) {
      return sources(path);
    }
    const code = /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name);
    return code ? [path] : [];
  });
}

/**
 * The unguarded lookups of each file that has any.
 *
 * @returns The count per path relative to `ui/`, sorted by path.
 */
function count(): Record<string, number> {
  const found: Record<string, number> = {};
  for (const path of sources(SRC).sort()) {
    let n = 0;
    for (const line of readFileSync(path, "utf8").split("\n")) {
      if (!GUARDED.test(line)) {
        n += (line.match(TEMPLATE_KEY) ?? []).length + (line.match(MAP_INDEX) ?? []).length;
      }
    }
    if (n > 0) {
      found[relative(UI, path)] = n;
    }
  }
  return found;
}

describe("lookups keyed by a server value", () => {
  it("finds both forms and leaves out a guarded line", () => {
    expect("t(`jobs.trigger.${run.trigger}`)".match(TEMPLATE_KEY)).toHaveLength(1);
    expect("KINDS[row.state]".match(MAP_INDEX)).toHaveLength(1);
    expect("GLYPHS[kind]".match(MAP_INDEX)).toHaveLength(1);
    expect("items[0]".match(MAP_INDEX)).toBeNull();
    expect(GUARDED.test("statusOf(KINDS, row.state)")).toBe(true);
  });

  it("never grows past the baseline", () => {
    const now = count();
    if (process.env.UPDATE_OPEN_VALUES === "1") {
      writeFileSync(BASELINE, `${JSON.stringify(now, null, 2)}\n`);
    }
    const baseline = JSON.parse(readFileSync(BASELINE, "utf8")) as Record<string, number>;
    const grown = Object.entries(now)
      .filter(([path, n]) => n > (baseline[path] ?? 0))
      .map(([path, n]) => `${path}: ${String(n)} (baseline ${String(baseline[path] ?? 0)})`);
    expect(
      grown,
      "A server value reaches a translation key or a map without a fallback: use statusOf, " +
        "wordFor or Object.hasOwn (#964). For the interface's own values, update " +
        "scripts/open-values-baseline.json with UPDATE_OPEN_VALUES=1 and say why.",
    ).toEqual([]);
    expect(now, "Fewer lookups than the baseline: lower it with UPDATE_OPEN_VALUES=1.").toEqual(
      baseline,
    );
  });
});
