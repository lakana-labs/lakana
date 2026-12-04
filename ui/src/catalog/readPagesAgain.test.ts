import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { type PagesAgain, readPagesAgain, usePagesAgain } from "./readPagesAgain";

interface Page {
  readonly rows: number[];
  readonly next: string | null;
}

/**
 * Renders the hook with a list, the language given as a prop.
 *
 * @param list - Everything but the language.
 * @returns The hook's render.
 */
function render(list: Omit<PagesAgain<Page>, "language">) {
  return renderHook(
    ({ language }) => {
      usePagesAgain({ ...list, language });
    },
    { initialProps: { language: 0 } },
  );
}

describe("readPagesAgain", () => {
  it("reads as many pages as are shown, and no further", async () => {
    const read = vi.fn((cursor: string | null) =>
      Promise.resolve({ rows: [1], next: cursor === null ? "c1" : "c2" }),
    );

    const { pages, last } = await readPagesAgain(read, (page: Page) => page.next, 2);

    expect(pages).toHaveLength(2);
    expect(last).toBe(pages[1]);
    expect(read.mock.calls.map(([cursor]) => cursor)).toEqual([null, "c1"]);
  });
});

describe("usePagesAgain", () => {
  it("reads the list from its start when no rows are shown yet", () => {
    const read = vi.fn(() => Promise.resolve({ rows: [], next: null }));
    const onNothingShown = vi.fn();
    const { rerender } = render({
      generation: { current: 0 },
      shownPages: () => null,
      read,
      cursorOf: (page) => page.next,
      onRead: vi.fn(),
      onFailed: vi.fn(),
      onNothingShown,
    });

    rerender({ language: 1 });

    expect(onNothingShown).toHaveBeenCalledTimes(1);
    expect(read).not.toHaveBeenCalled();
  });

  it("drops an answer or a failure once a newer read started", async () => {
    const generation = { current: 0 };
    let settle: (page: Page) => void = () => undefined;
    let fail: (failure: Error) => void = () => undefined;
    const onRead = vi.fn();
    const onFailed = vi.fn();
    const { rerender } = render({
      generation,
      shownPages: () => 1,
      read: () =>
        new Promise<Page>((resolve, reject) => {
          settle = resolve;
          fail = reject;
        }),
      cursorOf: (page) => page.next,
      onRead,
      onFailed,
      onNothingShown: vi.fn(),
    });

    rerender({ language: 1 });
    generation.current += 1;
    await act(async () => {
      settle({ rows: [1], next: null });
      await Promise.resolve();
    });
    rerender({ language: 2 });
    generation.current += 1;
    await act(async () => {
      fail(new Error("Bad Gateway"));
      await Promise.resolve();
    });

    expect(onRead).not.toHaveBeenCalled();
    expect(onFailed).not.toHaveBeenCalled();
  });
});
