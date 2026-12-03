/**
 * A run as the run page and the task page read it: again every two seconds while it is queued or
 * running (and, where its notifications show, every ten seconds while one of them is pending),
 * with its title and the breadcrumb above it.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";
import { useCallback, useState } from "react";

import { getRun, type RunOut } from "../api/jobs";
import type { Crumb } from "../shell/Breadcrumbs";
import { type LivePoll, useLivePoll } from "../shell/useLivePoll";
import "./jobStrings";
import { jobPath, jobsListPath } from "./paths";
import { DELIVERY_EVERY_MS, LIVE_EVERY_MS } from "./poll";
import { isGone } from "./PollProblem";
import { isActive } from "./status";

/**
 * How far a run's reads are: it is queued or running, it ended with a notification still
 * pending, or nothing about it changes any more. It only moves forward.
 */
type Phase = "live" | "delivering" | "done";

/** The order of the phases. */
const PHASES: readonly Phase[] = ["live", "delivering", "done"];

/**
 * Reads a run now and every two seconds while it is queued or running. Once it has ended, and
 * when `deliveries` is set, every ten seconds while one of its notifications is pending (they
 * are queued as the run ends), so their outcome changes in place. Never again after that, or
 * once the run is gone (404 or 403 before anything was read).
 *
 * @param environment - The run's environment.
 * @param runId - The run's id.
 * @param deliveries - Whether the page shows the run's notifications; no by default.
 * @returns The poll.
 */
export function useRun(environment: string, runId: string, deliveries = false): LivePoll<RunOut> {
  const [phase, setPhase] = useState<Phase>("live");
  const load = useCallback(() => getRun(environment, runId), [environment, runId]);
  const poll = useLivePoll(load, {
    everyMs: phase === "live" ? LIVE_EVERY_MS : DELIVERY_EVERY_MS,
    active: phase !== "done",
  });
  const run = poll.data;
  let next: Phase = phase;
  if (isGone(poll)) {
    next = "done";
  } else if (run !== undefined && !isActive(run)) {
    const pending = run.notifications.some((notification) => notification.state === "pending");
    next = deliveries && pending ? "delivering" : "done";
  }
  if (PHASES.indexOf(next) > PHASES.indexOf(phase)) {
    setPhase(next);
  }
  return poll;
}

/**
 * A run's title: "Run of {when}", with the repository for a run of no job, since a repository
 * has no page here; "Run" while it is not read.
 *
 * @param run - The run, or undefined while it is read.
 * @param t - The translation function.
 * @param when - Writes a timestamp, as `useWhen` gives it.
 * @returns The title.
 */
export function runTitle(
  run: RunOut | undefined,
  t: TFunction,
  when: (iso: string) => string,
): string {
  if (run === undefined) {
    return t("jobs.run.untitled");
  }
  return run.job === null
    ? t("jobs.run.titleOf", { when: when(run.created_at), repository: run.repository })
    : t("jobs.run.title", { when: when(run.created_at) });
}

/**
 * The breadcrumb's parts down to a run: Jobs, the environment and the run's job, which a run of
 * no job (or one not read yet) leaves out.
 *
 * @param environment - The run's environment.
 * @param run - The run, or undefined while it is read.
 * @param t - The translation function.
 * @returns The parts.
 */
export function runTrail(environment: string, run: RunOut | undefined, t: TFunction): Crumb[] {
  return [
    { to: "/jobs", label: t("areas.jobs.name") },
    { to: jobsListPath(environment), label: environment },
    ...(run === undefined || run.job === null
      ? []
      : [{ to: jobPath(environment, run.repository, run.job), label: run.job }]),
  ];
}
