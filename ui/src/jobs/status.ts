/**
 * What a run's and a task's state looks like: its glyph, whether it is over, and its failure code.
 *
 * @packageDocumentation
 */
import { ACTIVE_RUN_STATUSES, type RunOut, type RunStatus, type TaskStatus } from "../api/jobs";
import { statusOf, type StatusKind } from "../status/status";

/** The state of each run status the interface knows. */
const RUN_STATES: Readonly<Record<RunStatus, StatusKind>> = {
  queued: "queued",
  running: "running",
  succeeded: "succeeded",
  failed: "failed",
  cancelled: "cancelled",
};

/** The state of each task status the interface knows: waiting tasks look queued. */
const TASK_STATES: Readonly<Record<TaskStatus, StatusKind>> = {
  pending: "queued",
  ready: "queued",
  running: "running",
  succeeded: "succeeded",
  failed: "failed",
  upstream_failed: "upstream-failed",
  cancelled: "cancelled",
};

/**
 * The glyph of a run's state; the kinds are named like the states, and a status a newer server
 * sends is `other`, named by its code (pass it as the label's `value`).
 *
 * @param status - The run's status.
 * @returns The glyph kind.
 */
export function runStatusKind(status: string): StatusKind {
  return statusOf(RUN_STATES, status);
}

/**
 * The glyph of a task's state: waiting tasks look queued, the rest are named like their states,
 * and a status a newer server sends is `other`.
 *
 * @param status - The task's status.
 * @returns The glyph kind.
 */
export function taskStatusKind(status: string): StatusKind {
  return statusOf(TASK_STATES, status);
}

/** The state of each deploy status the interface knows. */
const DEPLOY_STATES: Readonly<Record<string, StatusKind>> = {
  queued: "queued",
  running: "running",
  succeeded: "succeeded",
  failed: "failed",
};

/**
 * The glyph of a deploy's state; a status a newer server sends is `other`, named by its code
 * (pass it as the label's `value`).
 *
 * @param status - The deploy's status.
 * @returns The glyph kind.
 */
export function deployStatusKind(status: string): StatusKind {
  return statusOf(DEPLOY_STATES, status);
}

/**
 * Whether a run is not over: the page keeps reading it.
 *
 * @param run - The run.
 * @param run.status - Its status.
 * @returns True while it is queued or running.
 */
export function isActive(run: Pick<RunOut, "status">): boolean {
  return ACTIVE_RUN_STATUSES.includes(run.status);
}

/** The failure codes the reference documents (`FailureOut`). */
export const FAILURE_CODES: readonly string[] = [
  "build_failed",
  "code_changed",
  "secret_refused",
  "no_runtime",
  "upstream_failed",
  "upstream_missing",
  "check_blocked",
  "check_error",
  "checks_unfinished",
  "query_invalid",
  "permission_denied",
  "not_found",
  "memory",
  "timeout",
  "cancelled",
  "worker_lost",
  "conflict",
  "internal",
];

/**
 * The code to show for a failure: a documented one as it is; `unknown` (old rows) and any code a
 * newer server sends as `internal`, as the reference says.
 *
 * @param code - The code the server sent.
 * @returns A documented code.
 */
export function failureCode(code: string): string {
  return FAILURE_CODES.includes(code) ? code : "internal";
}
