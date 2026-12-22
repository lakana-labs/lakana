import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, it } from "vitest";

// Vitest hands `?raw` CSS imports back empty, so the file is read directly.
const css = readFileSync(resolve(import.meta.dirname, "jobs.css"), "utf8");

/**
 * The declarations of the first rule whose selector list holds a selector.
 *
 * @param selector - One selector of the rule, as written.
 * @returns The rule's declarations, or an empty string when there is none.
 */
function declarations(selector: string): string {
  for (const [, selectors = "", body = ""] of css.matchAll(/([^{}]+){([^}]*)}/g)) {
    const listed = selectors
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .split(",")
      .map((part) => part.trim());
    if (listed.includes(selector)) {
      return body;
    }
  }
  return "";
}

it.each([
  ".jobs-failure a",
  ".jobs-waiting a",
  ".jobs-note a",
  ".jobs-fact a",
  ".jobs-list-more a",
  ".jobs-section .empty a",
  ".jobs-run-origin",
  ".jobs-version-link",
  ".jobs-source-dialog a",
])("darkens %s under the pointer and keeps the browser's underline (WCAG 1.4.1)", (selector) => {
  expect(declarations(`${selector}:hover`)).toMatch(/color:\s*var\(--color-accent-hover\)/);
  expect(declarations(selector)).not.toMatch(/text-decoration/);
});

it("keeps a failure's code above the row's link in a Jobs list", () => {
  expect(declarations(".jobs-list .jobs-code")).toMatch(/position:\s*relative/);
});

it("keeps the names in the Runs and Deploys tabs whole", () => {
  for (const scroll of ["jobs-tab-runs-scroll", "jobs-deploys-scroll"]) {
    expect(declarations(`.list-scroll.${scroll} .row-name`)).toMatch(/overflow-wrap:\s*normal/);
  }
});

it("keeps a deploy's version link's mark quiet, and sizes the source's dialog", () => {
  expect(declarations(".jobs-version-mark")).toMatch(/color:\s*var\(--color-text-muted\)/);
  expect(declarations(".dialog.jobs-source-dialog")).toMatch(/width:\s*min\(960px, 100%\)/);
});
