import { expect, type Page, test } from "@playwright/test";

import { fixStubNow } from "../clock";
import { SHOTS } from "./shots";

// Screenshots of every screen of the interface in light and dark, compared with the committed
// baselines in screenshots/ (docs/agent/testing.md, "Visual regression"). Run only inside the
// pinned Playwright image (`npm --prefix ui run visual`), so the fonts and the rendering are the
// same on every machine; `npm --prefix ui run visual:update` writes new baselines, which are
// reviewed like code.

/** The moment every screen is shown at: after the stubs' times, so "ago" reads the same. */
const NOW = Date.parse("2026-11-18T10:30:00Z");

// The stubs write their times from NOW ("an hour ago"), so they give the same answer on every
// run, as the browser's fixed clock does. This process's own Date stays real: Playwright's clock
// runs here too and needs it (e2e/clock.ts).
fixStubNow(NOW);

/**
 * Counts the page's requests that have not ended yet.
 *
 * @param page - The page, before it loads anything.
 * @returns The live count.
 */
function inFlight(page: Page): { count: number } {
  const open = { count: 0 };
  page.on("request", () => {
    open.count += 1;
  });
  const ended = (): void => {
    open.count -= 1;
  };
  page.on("requestfinished", ended);
  page.on("requestfailed", ended);
  return open;
}

/** How long no request may be open before the page counts as quiet. */
const QUIET_MS = 500;

/**
 * Waits until no request of the page has been open for {@link QUIET_MS}.
 *
 * @param open - Its open requests, from {@link inFlight}.
 * @param open.count - How many are open now.
 */
async function quiet(open: { count: number }): Promise<void> {
  let since = performance.now();
  await expect
    .poll(
      () => {
        if (open.count > 0) {
          since = performance.now();
        }
        return open.count === 0 && performance.now() - since >= QUIET_MS;
      },
      { intervals: [50], timeout: 10_000, message: "the page's requests did not end" },
    )
    .toBe(true);
}

/** Where the page notes that the pointer was pressed; it outlives a navigation. */
const PRESSED = "visual-pointer-pressed";

/**
 * Notes each press of the pointer from now on, for {@link restPointer}.
 *
 * @param page - The page, before it loads anything.
 */
async function watchPointer(page: Page): Promise<void> {
  await page.addInitScript((key) => {
    const note = (): void => {
      sessionStorage.setItem(key, "yes");
    };
    window.addEventListener("pointerdown", note, { capture: true });
  }, PRESSED);
}

/**
 * Moves the pointer to the corner if it was pressed, so the picture shows no hover of what lies
 * under the click's place. After the keyboard alone it stays: a mouse move would take away the
 * focus ring that belongs in the picture.
 *
 * @param page - The page, after the shot's `act`.
 */
async function restPointer(page: Page): Promise<void> {
  if (await page.evaluate((key) => sessionStorage.getItem(key) !== null, PRESSED)) {
    await page.mouse.move(0, 0);
  }
}

for (const shot of SHOTS) {
  // The phone projects of playwright.visual.config.ts take only the shots tagged @phone, the
  // desktop ones every shot but those tagged @phone-only.
  const tag =
    shot.phoneOnly === true ? ["@phone", "@phone-only"] : shot.phone === true ? ["@phone"] : [];
  test(shot.name, { tag }, async ({ page }) => {
    const open = inFlight(page);
    await page.clock.setFixedTime(NOW);
    await shot.stub(page);
    await watchPointer(page);
    await page.goto(shot.path);
    await expect(shot.ready(page)).toBeVisible({ timeout: 10_000 });
    if (shot.act !== undefined) {
      await shot.act(page);
      await restPointer(page);
    }
    // What loads on demand after the data, also after `act` or a navigation inside the page
    // (a place's Actions, a chunk, a dialog's own read), is in the picture too.
    if (shot.loadingState !== true) {
      await quiet(open);
    }
    // The fonts are part of the picture.
    await page.evaluate(() => document.fonts.ready);
    // Paint the whole page once more: a heading focused by script while the page was drawn
    // sometimes leaves one pixel of its focus ring behind in dark, which a full repaint clears.
    await page.evaluate(async () => {
      const frames = (): Promise<void> =>
        new Promise((done) => {
          requestAnimationFrame(() => {
            requestAnimationFrame(() => {
              done();
            });
          });
        });
      document.documentElement.style.opacity = "0.999";
      await frames();
      document.documentElement.style.opacity = "";
      await frames();
    });
    await expect(page).toHaveScreenshot(`${shot.baseline ?? shot.name}.png`, { fullPage: true });
  });
}
