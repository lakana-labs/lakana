/**
 * Send a test: a test message to a job's webhook from its Notifies fact, and what became of it.
 *
 * @packageDocumentation
 */
import { type JSX, useRef } from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";

import type { DeliveryOut, JobOut, NotifyOut } from "../api/jobs";
import { ReadFailed } from "../catalog/ReadFailed";
import { DOCS_URL } from "../shell/docs";
import { PendingButton } from "../shell/PendingButton";
import { useWhen } from "../shell/useWhen";
import { markedText, VisibleText } from "../shell/VisibleText";
import { problemText } from "../sign-in/messages";
import { DeliveryState } from "./delivery";
import "./notifyStrings";
import { type TestDelivery, useTestDelivery } from "./useTestDelivery";

/** The how-to's table of what a delivery can show, on the documentation site. */
const OUTCOMES_URL = `${DOCS_URL}how-to/get-told-when-a-job-fails/#what-a-delivery-can-show`;

/** Properties of {@link SendTest}. */
export interface SendTestProps {
  /** The job's environment. */
  readonly environment: string;
  /** The job. */
  readonly job: JobOut;
}

/**
 * Send a test, offered only when the server lists `notify_test` among the job's actions and the
 * job notifies; nothing otherwise.
 *
 * @param props - The environment and the job.
 * @param props.environment - The job's environment.
 * @param props.job - The job.
 * @returns The button with its outcome, or nothing.
 */
export function SendTest({ environment, job }: SendTestProps): JSX.Element | null {
  if (job.notify === null || !job.actions.includes("notify_test")) {
    return null;
  }
  return (
    <TestButton
      environment={environment}
      repository={job.repository}
      job={job.name}
      notify={job.notify}
    />
  );
}

/** Properties of {@link TestButton}. */
interface TestButtonProps {
  /** The job's environment. */
  readonly environment: string;
  /** The job's repository. */
  readonly repository: string;
  /** The job's name. */
  readonly job: string;
  /** Where the job notifies. */
  readonly notify: NotifyOut;
}

/**
 * The button, which waits while the test is queued and its delivery read, and the line under it
 * that says how it went. The focus stays on the button; Look again and Try again hand it back
 * to the button as they go.
 *
 * @param props - The job and where it notifies.
 * @param props.environment - The job's environment.
 * @param props.repository - The job's repository.
 * @param props.job - The job's name.
 * @param props.notify - Where the job notifies.
 * @returns The button and its outcome.
 */
function TestButton({ environment, repository, job, notify }: TestButtonProps): JSX.Element {
  const { t } = useTranslation();
  const test = useTestDelivery(environment, repository, job);
  const button = useRef<HTMLButtonElement>(null);
  const again = (): void => {
    test.lookAgain();
    button.current?.focus();
  };
  const busy = test.phase === "sending" || test.phase === "waiting";
  return (
    <div className="jobs-send-test">
      <PendingButton ref={button} className="button" pending={busy} onPress={test.send}>
        {t("jobs.notify.test.send")}
      </PendingButton>
      <p className="jobs-send-test-line" role="status">
        {busy ? (
          t("jobs.notify.test.sending")
        ) : (
          <Outcome test={test} notify={notify} onLookAgain={again} />
        )}
      </p>
      {!busy && test.refusal !== null && (
        <p className="jobs-send-test-line" role="alert">
          {problemText(t, test.refusal)}
        </p>
      )}
      {!busy && test.error !== null && <ReadFailed message={test.error} onRetry={again} />}
    </div>
  );
}

/** Properties of {@link Outcome}. */
interface OutcomeProps {
  /** The test, once its wait is over. */
  readonly test: TestDelivery;
  /** Where the job notifies. */
  readonly notify: NotifyOut;
  /** Waits again for the delivery. */
  readonly onLookAgain: () => void;
}

/**
 * How the test went, once the wait is over: delivered, failed with its reason and what to do,
 * or still queued or being tried with Look again. Nothing before a test, after a refusal or when
 * the last read failed (they show on their own).
 *
 * @param props - The test.
 * @param props.test - The test.
 * @param props.notify - Where the job notifies.
 * @param props.onLookAgain - Waits again.
 * @returns The outcome, or nothing.
 */
function Outcome({ test, notify, onLookAgain }: OutcomeProps): JSX.Element | null {
  const { t } = useTranslation();
  const when = useWhen();
  const delivery = test.delivery;
  if (delivery === null || test.refusal !== null || test.error !== null) {
    return null;
  }
  if (delivery.state === "delivered") {
    return (
      <>
        <DeliveryState notification={delivery} />{" "}
        {t("jobs.notify.test.delivered", {
          when: when(delivery.delivered_at ?? delivery.created_at),
        })}
      </>
    );
  }
  if (delivery.state === "failed") {
    return (
      <>
        <DeliveryState notification={delivery} /> <Reason delivery={delivery} />
        {notify.secret === undefined
          ? t("jobs.notify.test.failedNextNoSecret")
          : t("jobs.notify.test.failedNext", { secret: markedText(notify.secret) })}{" "}
        <a href={OUTCOMES_URL} target="_blank" rel="noopener noreferrer">
          {t("jobs.notify.whatItMeans")}
          <span className="visually-hidden"> {t("home.newTab")}</span>
        </a>
      </>
    );
  }
  return (
    <>
      <DeliveryState notification={delivery} />{" "}
      {delivery.attempts === 0 ? (
        t("jobs.notify.test.stillQueued")
      ) : (
        <>
          {t("jobs.notify.test.stillTrying", {
            n: delivery.attempts,
            max: delivery.max_attempts,
          })}{" "}
          <Reason delivery={delivery} />
        </>
      )}{" "}
      <Button className="button" onPress={onLookAgain}>
        {t("jobs.notify.test.lookAgain")}
      </Button>
    </>
  );
}

/**
 * The server's sentence on the last attempt, as it is (a fixed English sentence), with hidden
 * characters marked; nothing when there is none.
 *
 * @param props - The delivery.
 * @param props.delivery - The delivery.
 * @returns The reason and a space, or nothing.
 */
function Reason({ delivery }: { readonly delivery: DeliveryOut }): JSX.Element | null {
  if (delivery.last_result === null) {
    return null;
  }
  return (
    <>
      <span className="jobs-send-test-reason">
        <VisibleText text={delivery.last_result} />
      </span>{" "}
    </>
  );
}
