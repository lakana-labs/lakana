/**
 * Where a delivery of a webhook is, as a state: the test of a job's webhook and a run's
 * notifications show it the same way.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { Trans, useTranslation } from "react-i18next";

import type { NotificationOut } from "../api/jobs";
import { DOCS_URL } from "../shell/docs";
import { statusOf, type StatusKind } from "../status/status";
import { VisibleText } from "../shell/VisibleText";
import { StatusLabel } from "../status/StatusLabel";
import "./notifyStrings";

/** The how-to's table of what a delivery can show, on the documentation site. */
const OUTCOMES_URL = `${DOCS_URL}how-to/get-told-when-a-job-fails/#what-a-delivery-can-show`;

/** Where a delivery is, in the words of its states; another is a newer server's state, as sent. */
type DeliveryStep = "delivered" | "failed" | "queued" | "sending" | "retrying";

/** The state each step shows. */
const KINDS: Readonly<Record<DeliveryStep, StatusKind>> = {
  delivered: "succeeded",
  failed: "failed",
  queued: "queued",
  sending: "running",
  retrying: "running",
};

/**
 * Where a delivery is: delivered, failed, queued (pending, no worker has tried it yet), sending
 * (its first attempt has no answer yet) or retrying (pending after an attempt that answered); a
 * state a newer server adds is returned as sent.
 *
 * @param notification - The delivery's state, attempts and last answer.
 * @returns The step.
 */
function deliveryStep(
  notification: Pick<NotificationOut, "state" | "attempts" | "last_result">,
): DeliveryStep | NotificationOut["state"] {
  if (notification.state === "pending") {
    if (notification.attempts === 0) {
      return "queued";
    }
    return notification.last_result === null ? "sending" : "retrying";
  }
  return notification.state;
}

/**
 * The state a delivery shows: delivered is succeeded, failed is failed, a pending delivery no
 * worker has tried yet is queued, and one that is being sent or tried again is running.
 *
 * @param notification - The delivery's state, attempts and last answer.
 * @returns The state.
 */
export function deliveryKind(
  notification: Pick<NotificationOut, "state" | "attempts" | "last_result">,
): StatusKind {
  return statusOf(KINDS, deliveryStep(notification));
}

/** Properties of {@link DeliveryState}. */
export interface DeliveryStateProps {
  /** The delivery. */
  readonly notification: NotificationOut;
}

/**
 * A delivery's state as a pill: the glyph and the word (Delivered, Failed, Queued, Sending,
 * Retrying).
 *
 * @param props - The delivery.
 * @param props.notification - The delivery.
 * @returns The pill.
 */
export function DeliveryState({ notification }: DeliveryStateProps): JSX.Element {
  const { t } = useTranslation();
  const step = deliveryStep(notification);
  const kind = statusOf(KINDS, step);
  return kind === "other" ? (
    <StatusLabel kind={kind} value={step} />
  ) : (
    <StatusLabel kind={kind} label={t(`jobs.notify.states.${step}`)} />
  );
}

/** Properties of {@link DeliveryReason}. */
export interface DeliveryReasonProps {
  /** The delivery. */
  readonly notification: Pick<NotificationOut, "last_result">;
}

/**
 * The server's sentence on a delivery's last attempt, after "Last answer:" on a line of its own:
 * a fixed English sentence, lowercase and without a full stop, shown as it is with hidden
 * characters marked, so it never runs into the translated words around it. Nothing when the
 * server has none.
 *
 * @param props - The delivery.
 * @param props.notification - The delivery.
 * @returns The reason, or nothing.
 */
export function DeliveryReason({ notification }: DeliveryReasonProps): JSX.Element | null {
  const { t } = useTranslation();
  if (notification.last_result === null) {
    return null;
  }
  return (
    <span className="jobs-delivery-reason">
      <Trans
        t={t}
        i18nKey="jobs.notify.lastAnswer"
        components={{ reason: <VisibleText text={notification.last_result} /> }}
      />
    </span>
  );
}

/**
 * "What this means": the how-to's table of what a delivery can show, in a new tab.
 *
 * @returns The link.
 */
export function WhatItMeans(): JSX.Element {
  const { t } = useTranslation();
  return (
    <a href={OUTCOMES_URL} target="_blank" rel="noopener noreferrer">
      {t("jobs.notify.whatItMeans")}
      <span className="visually-hidden"> {t("home.newTab")}</span>
    </a>
  );
}
