import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, it } from "vitest";

// Vitest hands `?raw` CSS imports back empty, so the files are read directly.
const shell = readFileSync(resolve(import.meta.dirname, "shell.css"), "utf8");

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
