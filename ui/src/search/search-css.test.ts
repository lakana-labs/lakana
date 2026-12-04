import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, it } from "vitest";

// Vitest hands `?raw` CSS imports back empty, so the file is read directly.
const css = readFileSync(resolve(import.meta.dirname, "search.css"), "utf8");

it("brings the environment picker's rules: its label stands a gap from the button, the mark is red", () => {
  expect(css).toMatch(/^@import "\.\.\/shell\/environment\.css";/m);
});

it("keeps a hit's own rules where HitText imports them, so the palette's chunk has them", () => {
  const hit = readFileSync(resolve(import.meta.dirname, "hit.css"), "utf8");
  const text = readFileSync(resolve(import.meta.dirname, "HitText.tsx"), "utf8");
  expect(hit).toMatch(/\.hit-compact \.second\s*\{[^}]*display: inline/);
  expect(text).toMatch(/import "\.\/hit\.css";/);
  expect(css).not.toMatch(/\.hit/);
});
