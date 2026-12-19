import { readdirSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

import { DESKTOP_PROJECTS, PHONE_PROJECTS, type Shot, SHOTS } from "./shots";

// Every picture under screenshots/ belongs to a shot of SHOTS in a project that takes it, so a
// renamed or removed shot cannot leave its old baselines behind (docs/agent/testing.md, "Visual
// regression"). A missing picture already fails its own comparison.

/** Where the baselines are, by project. */
const SCREENSHOTS = join(import.meta.dirname, "screenshots");

/**
 * The pictures a shot is compared with.
 *
 * @param shot - The shot.
 * @returns Their paths, `<project>/<picture>.png`, one for each project that takes the shot.
 */
function pictures(shot: Shot): string[] {
  const projects = [
    ...(shot.phoneOnly === true ? [] : DESKTOP_PROJECTS),
    ...(shot.phone === true || shot.phoneOnly === true ? PHONE_PROJECTS : []),
  ];
  return projects.map((project) => `${project}/${shot.baseline ?? shot.name}.png`);
}

/** The pictures that shots take as their own; a shot with a `baseline` only borrows one. */
const OWN = new Set(SHOTS.filter((shot) => shot.baseline === undefined).flatMap(pictures));

test("every baseline belongs to a shot", () => {
  const orphans = readdirSync(SCREENSHOTS, { recursive: true, encoding: "utf8" })
    .map((path) => path.split("\\").join("/"))
    .filter((path) => path.endsWith(".png") && !OWN.has(path));
  expect(orphans, "delete these files, or add their shots back to SHOTS").toEqual([]);
});

test("a borrowed baseline is another shot's own picture", () => {
  const unowned = SHOTS.filter((shot) => shot.baseline !== undefined)
    .flatMap(pictures)
    .filter((path) => !OWN.has(path));
  expect(unowned, "name a shot that takes this picture itself, in the same project").toEqual([]);
});
