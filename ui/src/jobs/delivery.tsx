/**
 * Where a delivery of a webhook is, as a state: the test of a job's webhook and a run's
 * notifications show it the same way.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import type { NotificationOut } from "../api/jobs";
import type { StatusKind } from "../status/status";
import { StatusLabel } from "../status/StatusLabel";
import "./notifyStrings";

/** Where a delivery is, in the words of its states. */
type DeliveryStep = "delivered" | "failed" | "queued" | "retrying";

/** The state each step shows. */
const KINDS: Readonly<Record<DeliveryStep, StatusKind>> = {
  delivered: "succeeded",
  failed: "failed",
  queued: "queued",
  retrying: "running",
};

/**
 * Where a delivery is: delivered, failed, queued (pending, no worker has tried it yet) or
 * retrying (pending after an attempt).
 *
 * @param notification - The delivery's state and attempts.
 * @returns The step.
 */
function deliveryStep(notification: Pick<NotificationOut, "state" | "attempts">): DeliveryStep {
  if (notification.state === "pending") {
    return notification.attempts === 0 ? "queued" : "retrying";
  }
  return notification.state;
}

/**
 * The state a delivery shows: delivered is succeeded, failed is failed, a pending delivery no
 * worker has tried yet is queued, and one that is being tried is running.
 *
 * @param notification - The delivery's state and attempts.
 * @returns The state.
 */
export function deliveryKind(
  notification: Pick<NotificationOut, "state" | "attempts">,
): StatusKind {
  return KINDS[deliveryStep(notification)];
}

/** Properties of {@link DeliveryState}. */
export interface DeliveryStateProps {
  /** The delivery. */
  readonly notification: NotificationOut;
}

/**
 * A delivery's state as a pill: the glyph and the word (Delivered, Failed, Queued, Retrying).
 *
 * @param props - The delivery.
 * @param props.notification - The delivery.
 * @returns The pill.
 */
export function DeliveryState({ notification }: DeliveryStateProps): JSX.Element {
  const { t } = useTranslation();
  const step = deliveryStep(notification);
  return <StatusLabel kind={KINDS[step]} label={t(`jobs.notify.states.${step}`)} />;
}
