/**
 * The seven states a run, a task or a check can be in, and an eighth for a state the interface
 * does not know.
 *
 * @packageDocumentation
 */

/**
 * One of the seven states that have a glyph and a word, or `other`: a value a newer server sends
 * that the interface has no state for (an open list, #964), shown by the server's own word.
 */
export type StatusKind =
  | "succeeded"
  | "failed"
  | "warning"
  | "running"
  | "queued"
  | "upstream-failed"
  | "cancelled"
  | "other";

/** Every {@link StatusKind}, in the order the interface lists them. */
export const STATUS_KINDS: readonly StatusKind[] = [
  "succeeded",
  "failed",
  "warning",
  "running",
  "queued",
  "upstream-failed",
  "cancelled",
  "other",
];

/**
 * The state a server value shows: its own from the map, else `other`, so that a value of an open
 * list the interface does not know is drawn neutrally and named as the server sent it.
 *
 * @param glyphs - The state of each value the interface knows.
 * @param value - The server's value.
 * @returns The state.
 */
export function statusOf(
  glyphs: Readonly<Partial<Record<string, StatusKind>>>,
  value: string,
): StatusKind {
  const state = Object.hasOwn(glyphs, value) ? glyphs[value] : undefined;
  return state ?? "other";
}
