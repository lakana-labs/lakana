import { act, renderHook, type RenderHookResult } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api";
import { type DeliveryOut, getDelivery, notifyTest } from "../api/jobs";
import { aDelivery, DELIVERY_ID } from "../test/jobs";
import {
  type TestDelivery,
  TEST_READ_EVERY_MS,
  TEST_READS,
  useTestDelivery,
} from "./useTestDelivery";

vi.mock("../api/jobs", async (original) => ({
  ...(await original<typeof import("../api/jobs")>()),
  notifyTest: vi.fn(),
  getDelivery: vi.fn(),
}));

const PENDING = aDelivery({ state: "pending", attempts: 0, delivered_at: null });
const DELIVERED = aDelivery({ state: "delivered", attempts: 1 });
const UNAVAILABLE = new ApiError(503, "service_unavailable", "The server is busy; try again.");

/**
 * Lets the timers run for a while, with every answer they bring.
 *
 * @param ms - How long.
 */
async function tick(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/**
 * Answers the delivery's reads in turn, the last answer again after them; an error is thrown.
 *
 * @param answers - The deliveries, or the errors, in order.
 */
function answer(...answers: (DeliveryOut | Error)[]): void {
  let next = 0;
  vi.mocked(getDelivery).mockImplementation(() => {
    const value = answers[Math.min(next, answers.length - 1)];
    next += 1;
    return value instanceof Error ? Promise.reject(value) : Promise.resolve(value as DeliveryOut);
  });
}

/**
 * Follows the test of `daily_sales` and presses Send a test.
 *
 * @returns The hook's view.
 */
async function sent(): Promise<RenderHookResult<TestDelivery, unknown>> {
  const view = renderHook(() => useTestDelivery("prod", "analytics", "daily_sales"));
  act(() => {
    view.result.current.send();
  });
  await tick(0);
  return view;
}

/**
 * How many times the delivery was read.
 *
 * @returns The count.
 */
const reads = (): number => vi.mocked(getDelivery).mock.calls.length;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  vi.mocked(notifyTest).mockResolvedValue(DELIVERY_ID);
});

afterEach(() => {
  vi.useRealTimers();
  vi.mocked(notifyTest).mockReset();
  vi.mocked(getDelivery).mockReset();
});

describe("useTestDelivery", () => {
  it("waits as the command line does: 30 reads, one second apart", () => {
    expect(TEST_READS).toBe(30);
    expect(TEST_READ_EVERY_MS).toBe(1_000);
  });

  it("reads the delivery every second until it is no longer pending", async () => {
    answer(PENDING, aDelivery({ state: "pending", attempts: 1, delivered_at: null }), DELIVERED);
    const { result } = await sent();

    expect(notifyTest).toHaveBeenCalledWith("prod", "analytics", "daily_sales");
    expect(reads()).toBe(1);
    expect(result.current.phase).toBe("waiting");
    await tick(TEST_READ_EVERY_MS);
    expect(reads()).toBe(2);
    await tick(TEST_READ_EVERY_MS);

    expect(reads()).toBe(3);
    expect(result.current.phase).toBe("done");
    expect(result.current.delivery).toEqual(DELIVERED);
    await tick(10_000);
    expect(reads()).toBe(3);
    expect(
      vi.mocked(getDelivery).mock.calls.every(([env, id]) => env === "prod" && id === DELIVERY_ID),
    ).toBe(true);
  });

  it("stops after 30 reads of a delivery still pending", async () => {
    answer(PENDING);
    const { result } = await sent();

    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));
    expect(reads()).toBe(TEST_READS);
    expect(result.current.phase).toBe("done");
    expect(result.current.delivery).toEqual(PENDING);
    expect(result.current.error).toBeNull();
    await tick(10_000);
    expect(reads()).toBe(TEST_READS);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("goes on after a read that failed, and says so when the last one did", async () => {
    answer(UNAVAILABLE, DELIVERED);
    const first = await sent();
    await tick(TEST_READ_EVERY_MS);
    expect(reads()).toBe(2);
    expect(first.result.current.phase).toBe("done");
    expect(first.result.current.delivery).toEqual(DELIVERED);
    expect(first.result.current.error).toBeNull();
    first.unmount();

    vi.mocked(getDelivery).mockReset();
    answer(...Array<DeliveryOut | Error>(TEST_READS - 1).fill(PENDING), UNAVAILABLE);
    const second = await sent();
    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));

    expect(reads()).toBe(TEST_READS);
    expect(second.result.current.phase).toBe("done");
    expect(second.result.current.delivery).toEqual(PENDING);
    expect(second.result.current.error).toBe("The server is busy; try again.");
    expect(second.result.current.refusal).toBeNull();
  });

  it("ends the wait on a refusal", async () => {
    const gone = new ApiError(404, "not_found", "No delivery 4d1c in prod.");
    answer(PENDING, gone);
    const { result } = await sent();
    await tick(TEST_READ_EVERY_MS);

    expect(result.current.phase).toBe("done");
    expect(result.current.refusal).toBe(gone);
    expect(result.current.error).toBeNull();
    await tick(10_000);
    expect(reads()).toBe(2);
  });

  it("ends the wait at once when the server refuses the test", async () => {
    const refused = new ApiError(409, "conflict", "Job daily_sales has no usable notify in prod.");
    vi.mocked(notifyTest).mockRejectedValue(refused);
    const { result } = await sent();

    expect(result.current.phase).toBe("done");
    expect(result.current.refusal).toBe(refused);
    expect(reads()).toBe(0);
  });

  it("says when the test could not be sent, and Look again sends nothing again", async () => {
    vi.mocked(notifyTest).mockRejectedValueOnce(UNAVAILABLE);
    answer(DELIVERED);
    const { result } = await sent();

    expect(result.current.phase).toBe("done");
    expect(result.current.error).toBe("The server is busy; try again.");
    expect(result.current.queued).toBe(false);
    expect(result.current.delivery).toBeNull();
    expect(reads()).toBe(0);

    act(() => {
      result.current.lookAgain();
    });
    await tick(10_000);
    expect(result.current.phase).toBe("done");
    expect(result.current.error).toBe("The server is busy; try again.");
    expect(notifyTest).toHaveBeenCalledTimes(1);
    expect(reads()).toBe(0);
  });

  it("waits again for the same delivery with Look again", async () => {
    answer(PENDING);
    const { result } = await sent();
    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));
    expect(result.current.phase).toBe("done");
    expect(result.current.queued).toBe(true);

    act(() => {
      result.current.lookAgain();
    });
    expect(result.current.phase).toBe("waiting");
    expect(result.current.delivery).toEqual(PENDING);
    await tick(0);
    await tick(TEST_READ_EVERY_MS * (TEST_READS - 1));

    expect(reads()).toBe(2 * TEST_READS);
    expect(result.current.phase).toBe("done");
    expect(notifyTest).toHaveBeenCalledTimes(1);
    expect(vi.mocked(getDelivery).mock.calls.every(([, id]) => id === DELIVERY_ID)).toBe(true);
    await tick(10_000);
    expect(reads()).toBe(2 * TEST_READS);
  });

  it("ignores the late answer of a test a new one replaced", async () => {
    const second = "0e9f8a7b-6c5d-4e3f-a2b1-c0d9e8f7a6b5";
    vi.mocked(notifyTest).mockResolvedValueOnce(DELIVERY_ID).mockResolvedValueOnce(second);
    let releaseFirst: (delivery: DeliveryOut) => void = () => undefined;
    vi.mocked(getDelivery).mockImplementation((_env, id) =>
      id === DELIVERY_ID
        ? new Promise<DeliveryOut>((resolve) => {
            releaseFirst = resolve;
          })
        : Promise.resolve(aDelivery({ id: second, state: "delivered", attempts: 1 })),
    );
    const { result } = await sent();
    expect(result.current.phase).toBe("waiting");

    act(() => {
      result.current.send();
    });
    await tick(0);
    expect(result.current.delivery?.id).toBe(second);
    expect(result.current.phase).toBe("done");

    await act(async () => {
      releaseFirst(aDelivery({ state: "failed", attempts: 5, last_result: "timeout" }));
      await Promise.resolve();
    });
    await tick(10_000);
    expect(result.current.delivery?.id).toBe(second);
    expect(result.current.delivery?.state).toBe("delivered");
    expect(reads()).toBe(2);
  });

  it("ignores the late queueing of a test a new one replaced, and of a page that is gone", async () => {
    const second = "0e9f8a7b-6c5d-4e3f-a2b1-c0d9e8f7a6b5";
    let queueFirst: (id: string) => void = () => undefined;
    vi.mocked(notifyTest)
      .mockImplementationOnce(
        () =>
          new Promise<string>((resolve) => {
            queueFirst = resolve;
          }),
      )
      .mockResolvedValueOnce(second);
    answer(aDelivery({ id: second, state: "delivered", attempts: 1 }));
    const { result } = await sent();
    expect(result.current.phase).toBe("sending");

    act(() => {
      result.current.send();
    });
    await tick(0);
    await act(async () => {
      queueFirst(DELIVERY_ID);
      await Promise.resolve();
    });
    await tick(10_000);

    expect(vi.mocked(getDelivery).mock.calls.map(([, id]) => id)).toEqual([second]);
    expect(result.current.delivery?.id).toBe(second);
  });

  it("changes nothing when the test is refused after the page is gone", async () => {
    let refuse: (error: Error) => void = () => undefined;
    vi.mocked(notifyTest).mockImplementationOnce(
      () =>
        new Promise<string>((_resolve, reject) => {
          refuse = reject;
        }),
    );
    const { result, unmount } = await sent();
    expect(result.current.phase).toBe("sending");
    unmount();

    await act(async () => {
      refuse(new ApiError(409, "conflict", "Job daily_sales has no usable notify in prod."));
      await Promise.resolve();
    });

    expect(result.current.phase).toBe("sending");
    expect(reads()).toBe(0);
  });

  it("reads nothing once the page is gone", async () => {
    answer(PENDING);
    const { unmount } = await sent();
    await tick(TEST_READ_EVERY_MS);
    expect(reads()).toBe(2);

    unmount();
    await tick(60_000);

    expect(reads()).toBe(2);
    expect(vi.getTimerCount()).toBe(0);
  });
});
