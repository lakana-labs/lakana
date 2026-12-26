// The rule `lakana/open-values` guards the open lists of the stability promise
// (docs/site/reference/stability.md, "Open lists"), so each form it must catch, and each check it
// must accept, is a case of a fixture that the project's own config lints. A bypass found later
// (#998 lists the first ones) becomes a case here.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { ESLint, type Linter } from "eslint";
import { beforeAll, describe, expect, it } from "vitest";

const UI = join(dirname(fileURLToPath(import.meta.url)), "..");
const FIXTURES = join(UI, "scripts", "lint-fixtures");
const REFUSED = join(FIXTURES, "open-values-refused.tsx");
const ALLOWED = join(FIXTURES, "open-values-allowed.tsx");

/** Each case of the refused fixture, with the line of the code after its comments. */
const CASES = readFileSync(REFUSED, "utf8")
  .split("\n")
  .flatMap((line, index, all) => {
    const name = /^\s*\/\/ refused: (.*)$/.exec(line)?.[1];
    const next = all.findIndex((other, at) => at > index && !/^\s*\/\//.test(other));
    return name === undefined ? [] : [{ name, line: next + 1 }];
  });

const reported = new Map<string, Linter.LintMessage[]>();

beforeAll(async () => {
  const eslint = new ESLint({ cwd: UI, ignore: false });
  for (const result of await eslint.lintFiles([REFUSED, ALLOWED])) {
    reported.set(
      result.filePath,
      result.messages.filter((one) => one.ruleId === "lakana/open-values" || one.fatal === true),
    );
  }
}, 120_000);

describe("lookups by a value the server may add to", () => {
  it.each(CASES)("refuses $name", ({ line }) => {
    expect(reported.get(REFUSED)?.map((one) => one.line)).toContain(line);
  });

  it("reports nothing in the refused fixture but its cases", () => {
    const lines = new Set(reported.get(REFUSED)?.map((one) => one.line));

    expect([...lines].sort((a, b) => a - b)).toEqual(CASES.map((one) => one.line));
  });

  it("accepts the interface's own values, and a server value behind a check", () => {
    expect(reported.get(ALLOWED)).toEqual([]);
  });
});
