/**
 * The test of a job's webhook: queue it, then wait for its delivery as `lakana job notify-test`
 * does.
 *
 * @packageDocumentation
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../api";
import { type DeliveryOut, getDelivery, notifyTest } from "../api/jobs";
import { problemText } from "../sign-in/messages";

/** How many times a wait reads the delivery: the command line's `_NOTIFY_POLLS`. */
export const TEST_READS = 30;

/** How long a wait leaves between two reads: the command line's one second. */
export const TEST_READ_EVERY_MS = 1_000;

/** The statuses that are the server's refusal, not a failure to reach it. */
const REFUSALS = [403, 404, 409, 422];

/** What {@link useTestDelivery} hands back. */
export interface TestDelivery {
  /**
   * Where the test is: nothing sent yet, the test being queued, its delivery being waited for,
   * or the wait over.
   */
  readonly phase: "idle" | "sending" | "waiting" | "done";
  /** The delivery as last read; null before the first read. */
  readonly delivery: DeliveryOut | null;
  /** The server's refusal of the test or of a read (403, 404, 409, 422); it ends the wait. */
  readonly refusal: ApiError | null;
  /** Why the last request failed (the server unreachable, a 5xx), in words; null otherwise. */
  readonly error: string | null;
  /**
   * Whether the server queued the test, so its delivery can be read again; false before, and
   * when the test could not be sent (a failed request may still have queued one, so it is never
   * sent again on its own: Send a test is the way to try again).
   */
  readonly queued: boolean;
  /** Queues a new test and waits for it; a wait still going is dropped. */
  readonly send: () => void;
  /** Waits again for the same delivery; does nothing when the test was never queued. */
  readonly lookAgain: () => void;
}

/** The state of a test, without its actions. */
interface TestState {
  /** Where the test is. */
  readonly phase: TestDelivery["phase"];
  /** The delivery as last read. */
  readonly delivery: DeliveryOut | null;
  /** The server's refusal. */
  readonly refusal: ApiError | null;
  /** What the last request threw, when it failed without a refusal. */
  readonly failure: unknown;
  /** Whether the server queued the test. */
  readonly queued: boolean;
}

/** Nothing sent yet. */
const IDLE: TestState = {
  phase: "idle",
  delivery: null,
  refusal: null,
  failure: null,
  queued: false,
};

/**
 * Whether an error is the server's refusal.
 *
 * @param error - What a request threw.
 * @returns True for a 403, 404, 409 or 422.
 */
function isRefusal(error: unknown): error is ApiError {
  return error instanceof ApiError && REFUSALS.includes(error.status);
}

/**
 * Sends a test message to a job's webhook and waits for its delivery: the delivery is read at
 * once and every {@link TEST_READ_EVERY_MS} while it is pending, at most {@link TEST_READS}
 * times. A read that fails counts as a read and the wait goes on; a refusal ends it. Each wait
 * carries a token, so the late answer of a wait that a new one replaced, or of a page that is
 * gone, changes nothing; the timer is cleared on unmount.
 *
 * @param environment - The job's environment.
 * @param repository - The job's repository.
 * @param job - The job's name.
 * @returns The test's state, and Send and Look again.
 */
export function useTestDelivery(
  environment: string,
  repository: string,
  job: string,
): TestDelivery {
  const { t } = useTranslation();
  const [state, setState] = useState<TestState>(IDLE);
  const token = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const deliveryId = useRef<string | null>(null);

  /** Drops the wait that is going on, and returns the token of the next one. */
  const drop = useCallback((): number => {
    clearTimeout(timer.current);
    timer.current = undefined;
    token.current += 1;
    return token.current;
  }, []);

  useEffect(() => () => void drop(), [drop]);

  const wait = useCallback(
    (id: string, mine: number): void => {
      let reads = 0;
      const read = async (): Promise<void> => {
        reads += 1;
        let delivery: DeliveryOut | null = null;
        let failure: unknown = null;
        try {
          delivery = await getDelivery(environment, id);
        } catch (error) {
          failure = error;
        }
        if (mine !== token.current) {
          return;
        }
        if (isRefusal(failure)) {
          setState((was) => ({ ...was, phase: "done", refusal: failure, failure: null }));
          return;
        }
        const over = reads >= TEST_READS || (delivery !== null && delivery.state !== "pending");
        setState((was) => ({
          ...was,
          phase: over ? "done" : "waiting",
          delivery: delivery ?? was.delivery,
          refusal: null,
          failure: over ? failure : null,
        }));
        if (!over) {
          timer.current = setTimeout(() => void read(), TEST_READ_EVERY_MS);
        }
      };
      void read();
    },
    [environment],
  );

  const send = useCallback((): void => {
    const mine = drop();
    deliveryId.current = null;
    setState({ ...IDLE, phase: "sending" });
    notifyTest(environment, repository, job).then(
      (id) => {
        if (mine === token.current) {
          deliveryId.current = id;
          setState((was) => ({ ...was, phase: "waiting", queued: true }));
          wait(id, mine);
        }
      },
      (error: unknown) => {
        if (mine === token.current) {
          setState({
            ...IDLE,
            phase: "done",
            ...(isRefusal(error) ? { refusal: error } : { failure: error }),
          });
        }
      },
    );
  }, [drop, environment, repository, job, wait]);

  const lookAgain = useCallback((): void => {
    const id = deliveryId.current;
    if (id === null) {
      return;
    }
    const mine = drop();
    setState((was) => ({ ...was, phase: "waiting", refusal: null, failure: null }));
    wait(id, mine);
  }, [drop, wait]);

  return {
    phase: state.phase,
    delivery: state.delivery,
    refusal: state.refusal,
    error: state.failure === null ? null : problemText(t, state.failure),
    queued: state.queued,
    send,
    lookAgain,
  };
}
