/**
 * The time the stubs write their times from ("an hour ago", a step-up that ends in fifteen
 * minutes): the real time, or the moment the visual suite fixes (`fixStubNow`), so its pictures
 * read the same on every run.
 *
 * The visual suite once replaced this process's global `Date` instead. Playwright's own clock
 * runs in this process too and records `Date.now()` when `page.clock.setFixedTime` is called;
 * the page then counts the gap from that moment to the real time as time that has passed. Once
 * the fixed moment lay more than 2^31 ms (about 24.86 days) in the past, the page's clock never
 * fired a timer or an animation frame again. Only the stubs' times may be fixed, never `Date`
 * itself.
 *
 * @packageDocumentation
 */

/** The fixed moment, or undefined for the real time. */
let fixed: number | undefined;

/**
 * Fixes the moment the stubs of this process write their times from.
 *
 * @param ms - The moment, in milliseconds since the epoch.
 */
export function fixStubNow(ms: number): void {
  fixed = ms;
}

/**
 * The moment the stubs write their times from.
 *
 * @returns The fixed moment if the suite fixed one, else the real time, in milliseconds since
 *   the epoch.
 */
export function stubNow(): number {
  return fixed ?? Date.now();
}
