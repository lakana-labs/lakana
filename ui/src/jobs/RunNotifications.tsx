/**
 * A run's notifications on its page: each message the run queued for the job's webhook, and how
 * its delivery went. Loaded only for a run that queued one.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import type { NotificationOut } from "../api/jobs";
import { useWhen } from "../shell/useWhen";
import { VisibleText } from "../shell/VisibleText";
import { DeliveryReason, DeliveryState, WhatItMeans } from "./delivery";
import "./notifyStrings";

/** The events the interface has words for; a newer server's event shows as it is. */
const EVENTS: ReadonlySet<string> = new Set([
  "failed",
  "recovered",
  "columns_changed",
  "health",
  "test",
]);

/** Properties of {@link RunNotifications}. */
export interface RunNotificationsProps {
  /** The run's notifications, oldest first, as the server sends them. */
  readonly notifications: readonly NotificationOut[];
  /** The id of the heading that names the list. */
  readonly labelledBy: string;
}

/**
 * The run's notifications as a table in the server's order: the event, when it was delivered
 * (or queued, until it is), its state with the attempt while it is tried again, and why a
 * delivery failed or is tried again, in the server's words, with what a failure means. The rows
 * open nothing: a delivery has no page of its own.
 *
 * @param props - The notifications and their heading.
 * @param props.notifications - The run's notifications, oldest first.
 * @param props.labelledBy - The id of the heading that names the list.
 * @returns The table.
 */
export default function RunNotifications({
  notifications,
  labelledBy,
}: RunNotificationsProps): JSX.Element {
  const { t } = useTranslation();
  const when = useWhen();
  return (
    <div
      className="list-scroll jobs-notifications-scroll"
      role="region"
      aria-labelledby={labelledBy}
      // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
    >
      <table className="list list-static" aria-labelledby={labelledBy}>
        <thead>
          <tr>
            <th scope="col">{t("jobs.notify.columns.event")}</th>
            <th scope="col">{t("jobs.notify.columns.when")}</th>
            <th scope="col">{t("jobs.notify.columns.outcome")}</th>
            <th scope="col">{t("jobs.notify.columns.why")}</th>
          </tr>
        </thead>
        <tbody>
          {notifications.map((notification) => {
            const tried = notification.state === "pending" && notification.attempts > 0;
            return (
              <tr key={notification.id}>
                <td>
                  {EVENTS.has(notification.event) ? (
                    t(`jobs.notify.events.${notification.event}`)
                  ) : (
                    <VisibleText text={notification.event} />
                  )}
                </td>
                <td>
                  {notification.state === "delivered"
                    ? notification.delivered_at !== null && when(notification.delivered_at)
                    : t("jobs.notify.queuedAt", { when: when(notification.created_at) })}
                </td>
                <td>
                  <span className="jobs-delivery-outcome">
                    <DeliveryState notification={notification} />
                    {tried && " "}
                    {tried && (
                      <span className="jobs-delivery-attempt">
                        {t("jobs.notify.attemptOf", {
                          n: notification.attempts,
                          max: notification.max_attempts,
                        })}
                      </span>
                    )}
                  </span>
                </td>
                <td className="jobs-delivery-why">
                  {(tried || notification.state === "failed") && (
                    <DeliveryReason notification={notification} />
                  )}
                  {notification.state === "failed" && <WhatItMeans />}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
