import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, it } from "vitest";

// Vitest hands `?raw` CSS imports back empty, so the files are read directly.
const screen = readFileSync(resolve(import.meta.dirname, "screen.css"), "utf8");
const shell = readFileSync(resolve(import.meta.dirname, "shell.css"), "utf8");
const table = readFileSync(resolve(import.meta.dirname, "../catalog/table/table.css"), "utf8");

it("right-aligns numbers with tabular figures", () => {
  expect(screen).toMatch(
    /\.list \.number\s*{[^}]*text-align:\s*right;[^}]*font-variant-numeric:\s*tabular-nums/,
  );
});

it("lays a horizontal radio group out in a row that wraps, with its label and texts above", () => {
  expect(screen).toMatch(/\.field\[data-orientation="horizontal"\]\s*{[^}]*flex-flow:\s*row wrap;/);
  expect(screen).toMatch(
    /\.field\[data-orientation="horizontal"\] > :not\(\.radio-field\)\s*{[^}]*flex-basis:\s*100%;/,
  );
});

it("sets the controls at a toolbar's end --control-gap apart", () => {
  expect(screen).toMatch(/\.toolbar-end\s*{[^}]*gap:\s*var\(--control-gap\)/);
});

it("draws column heads as small muted labels", () => {
  expect(screen).toMatch(
    /\.list th\s*{[^}]*color:\s*var\(--color-text-muted\);[^}]*font-size:\s*var\(--type-label-size\);/,
  );
});

it("leaves no literal 32 px minimum height (a control's) in any stylesheet", () => {
  const root = resolve(import.meta.dirname, "..");
  const sheets = readdirSync(root, { recursive: true, encoding: "utf8" }).filter((path) =>
    path.endsWith(".css"),
  );
  expect(sheets.length).toBeGreaterThan(10);
  for (const path of sheets) {
    const css = readFileSync(resolve(root, path), "utf8");
    expect(css, path).not.toMatch(/min-height:\s*32px/);
  }
});

it("keeps a list of facts without hover on every page, after the hover of a list that opens (#907)", () => {
  expect(table).not.toMatch(/\.list-static tbody tr:hover/);
  const hover = screen.indexOf(".list tbody tr:hover");
  const still = screen.search(/\.list-static tbody tr:hover\s*{[^}]*background:\s*none;/);
  expect(hover).toBeGreaterThan(-1);
  expect(still).toBeGreaterThan(hover);
});

it("breaks a long value of a list of facts anywhere on the table page only (#907)", () => {
  // Everywhere, it would let a list squeeze a short column until its words break.
  expect(screen).not.toMatch(/\.list-static td/);
  expect(table).toMatch(
    /:where\(\.table-page\) \.list-static td\s*{[^}]*overflow-wrap:\s*anywhere;/,
  );
  expect(table).not.toMatch(/(^|[},]\s*)\.list-static td/m);
});

/** Blocks drawn as banners on purpose that no paragraph on a page wears, and why. */
const NOT_A_PAGE_PARAGRAPH: Readonly<Record<string, string>> = {
  ".home-update": "Home's update note is a <div>; its sentence is exempt as `.home-update > p`",
  ".notice": "a sign-in notice is an <li> outside any page, with its own 720 px",
};

it("lets a paragraph that is a block span its column: a banner, a notice, the update note (#820)", () => {
  const cap = /\.page :where\(p:not\(([^{]*)\)\)\s*{/.exec(shell)?.[1] ?? "";
  const exempt = cap.split(",").map((part) => part.trim());
  expect(exempt).toEqual([
    ".step-error",
    ".step-warning",
    ".step-notice",
    ".page-notice",
    ".home-update > p",
  ]);
  // Every block drawn as a banner: a visible bar on its starting side (any width, physical or
  // logical) and a tint behind. Each is exempt from the cap, or a deliberate exception above.
  const bar = /border-(?:left|inline-start)(?:-width)?:\s*(?!0[;\s]|none|transparent)[^;]*;/;
  const root = resolve(import.meta.dirname, "..");
  const banners = readdirSync(root, { recursive: true, encoding: "utf8" })
    .filter((path) => path.endsWith(".css"))
    .flatMap((path) =>
      [
        ...readFileSync(resolve(root, path), "utf8")
          .replace(/\/\*[\s\S]*?\*\//g, "")
          .matchAll(/([^{}]+){([^}]*)}/g),
      ]
        .filter(
          ([, , body = ""]) =>
            bar.test(body) &&
            !/border-(?:left|inline-start)[^;]*transparent/.test(body) &&
            /background(?:-color)?:\s*(?!none|transparent)/.test(body),
        )
        .flatMap(([, selectors = ""]) => selectors.split(",").map((one) => one.trim())),
    );
  expect(banners.length).toBeGreaterThan(0);
  for (const banner of banners) {
    expect(
      exempt.includes(banner) || banner in NOT_A_PAGE_PARAGRAPH,
      `${banner} is a banner: exempt it from the reading width, or explain why not`,
    ).toBe(true);
  }
  // Each exception is still a banner, so the list cannot go stale.
  for (const exception of Object.keys(NOT_A_PAGE_PARAGRAPH)) {
    expect(banners).toContain(exception);
  }
});
