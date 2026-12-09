/**
 * What a query run's state looks like.
 *
 * @packageDocumentation
 */
import { statusOf, type StatusKind } from "../status/status";

/** The state of each run status the interface knows: five of the glyphs' kinds, in upper case. */
const STATES: Readonly<Record<string, StatusKind>> = {
  QUEUED: "queued",
  RUNNING: "running",
  SUCCEEDED: "succeeded",
  FAILED: "failed",
  CANCELLED: "cancelled",
};

/**
 * The glyph of a query run's state; a status a newer server sends is `other`, named by its code
 * (pass it as the label's `value`).
 *
 * @param status - The run's status.
 * @returns The glyph kind.
 */
export function queryRunKind(status: string): StatusKind {
  return statusOf(STATES, status);
}
