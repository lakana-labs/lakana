// Every set of values in an answer is open (#964, docs/site/reference/stability.md, "Open lists"):
// a value a newer server adds must show by its code, never as a translation key, an empty glyph
// or a crash. Three lookups break on such a value: a translation key built from a value
// (t(`jobs.trigger.${x}`), t("jobs.trigger." + x), <Trans i18nKey={`…${x}`}>) and an UPPER_CASE
// map indexed by one (KINDS[row.state]). This ratchet lists each one per file, as written, and
// fails on one the baseline does not hold. Route the value through `statusOf`
// (src/status/status.ts) or `wordFor` (src/i18n/serverWord.ts), whose keys are not t() calls, or
// index a map only behind `Object.hasOwn(MAP, key)` on the same line, which the ratchet accepts.
// A key built only from UPPER_CASE constants (t(`${P}.title`)) is not counted: it holds no value.
// A lookup of the interface's own values (a tab, an area, a step of a form) is safe: add it with
// UPDATE_OPEN_VALUES=1 and say why in the pull request. A lookup that goes must leave the
// baseline the same way, so it stays exact. The lookups the baseline holds are audited in #998.
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const UI = join(dirname(fileURLToPath(import.meta.url)), "..");
const SRC = join(UI, "src");
const BASELINE = join(UI, "scripts", "open-values-baseline.json");

/** A key built in a template: t(`prefix.${value}`) or i18nKey={`prefix.${value}`}. */
const TEMPLATE_KEY = /(?:\bt\(\s*|\bi18nKey=\{\s*)`([^`]*)`/g;
/** A key built by concatenation: t("prefix." + value). */
const CONCAT_KEY = /(?:\bt\(\s*|\bi18nKey=\{\s*)(["'][^"']*["']\s*\+\s*[^,)}]+)/g;
/** An UPPER_CASE map indexed by a variable or a field: KINDS[row.state], PLACES[kind]. */
const MAP_INDEX = /\b([A-Z][A-Z0-9_]+)\??\.?\[\s*([A-Za-z_$][\w$]*(?:\??\.[\w$]+)*)[^\]]*\]/g;
/** An interpolation of UPPER_CASE constants only, which can hold no server value. */
const CONSTANT = /^\s*[A-Z][A-Z0-9_]*\s*$/;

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
 * The unguarded lookups of one line of code, as written.
 *
 * @param line - The line.
 * @returns The lookups.
 */
export function lookups(line: string): string[] {
  const code = line.replace(/^\s*(\/\/|\*|\/\*).*$/, "").replace(/\s\/\/.*$/, "");
  const found: string[] = [];
  for (const match of code.matchAll(TEMPLATE_KEY)) {
    const parts = [...(match[1] ?? "").matchAll(/\$\{([^}]*)\}/g)].map((part) => part[1] ?? "");
    if (parts.length > 0 && !parts.every((part) => CONSTANT.test(part))) {
      found.push(match[0]);
    }
  }
  for (const match of code.matchAll(CONCAT_KEY)) {
    found.push(match[0]);
  }
  for (const match of code.matchAll(MAP_INDEX)) {
    const [whole, map, key] = match;
    const guard = new RegExp(
      `Object\\.hasOwn\\(\\s*${map ?? ""}\\s*,\\s*${(key ?? "").replace(/[.?$]/g, "\\$&")}\\s*\\)`,
    );
    if (!guard.test(code)) {
      found.push(whole);
    }
  }
  return found;
}

/**
 * The unguarded lookups of each file that has any.
 *
 * @returns The lookups per path relative to `ui/`, each list sorted.
 */
function scan(): Record<string, string[]> {
  const found: Record<string, string[]> = {};
  for (const path of sources(SRC).sort()) {
    const all = readFileSync(path, "utf8").split("\n").flatMap(lookups).sort();
    if (all.length > 0) {
      found[relative(UI, path)] = all;
    }
  }
  return found;
}

describe("lookups keyed by a server value", () => {
  it("finds each form, and leaves out a guarded lookup, a constant key and a comment", () => {
    expect(lookups("t(`jobs.trigger.${run.trigger}`)")).toHaveLength(1);
    expect(lookups('t("jobs.trigger." + run.trigger)')).toHaveLength(1);
    expect(lookups("<Trans i18nKey={`notes.${kind}`} />")).toHaveLength(1);
    expect(lookups("KINDS[row.state]")).toHaveLength(1);
    expect(lookups("KINDS[row.state as Kind]")).toHaveLength(1);
    expect(lookups("t(`${P}.title`)")).toEqual([]);
    expect(lookups("t(`${P}.states.${state}`)")).toHaveLength(1);
    expect(lookups("items[0]")).toEqual([]);
    expect(lookups("Object.hasOwn(KINDS, kind) ? KINDS[kind] : 3")).toEqual([]);
    expect(lookups("Object.hasOwn(OTHER, kind) ? KINDS[kind] : 3")).toHaveLength(1);
    expect(lookups("wordFor(t, `jobs.trigger.${x}`, x)")).toEqual([]);
    expect(lookups("// t(`jobs.trigger.${x}`)")).toEqual([]);
    expect(lookups(" * KINDS[row.state]")).toEqual([]);
  });

  it("holds no lookup the baseline does not", () => {
    const now = scan();
    if (process.env.UPDATE_OPEN_VALUES === "1") {
      writeFileSync(BASELINE, `${JSON.stringify(now, null, 2)}\n`);
    }
    const baseline = JSON.parse(readFileSync(BASELINE, "utf8")) as Record<string, string[]>;
    const added = Object.entries(now).flatMap(([path, found]) => {
      const known = [...(baseline[path] ?? [])];
      return found
        .filter((lookup) => {
          const at = known.indexOf(lookup);
          if (at === -1) {
            return true;
          }
          known.splice(at, 1);
          return false;
        })
        .map((lookup) => `${path}: ${lookup}`);
    });
    expect(
      added,
      "A server value reaches a translation key or a map without a fallback: use statusOf, " +
        "wordFor or Object.hasOwn (#964). For the interface's own values, update " +
        "scripts/open-values-baseline.json with UPDATE_OPEN_VALUES=1 and say why.",
    ).toEqual([]);
    expect(now, "A lookup left: update the baseline with UPDATE_OPEN_VALUES=1.").toEqual(baseline);
  });
});
