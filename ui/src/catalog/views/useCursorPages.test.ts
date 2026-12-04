import { act, renderHook, waitFor } from "@testing-library/react";
import i18next from "i18next";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api";
import type { CursorPage } from "../../api/manage";
import { textLanguageSaved } from "../../shell/textLanguage";
import { useCursorPages } from "./useCursorPages";

/**
 * A page of numbers.
 *
 * @param items - The numbers.
 * @param nextCursor - The cursor of the next page.
 * @returns The page.
 */
function page(items: number[], nextCursor: string | null): CursorPage<number> {
  return { items, nextCursor };
}

describe("useCursorPages", () => {
  it("shows once a row a later page repeats, when it knows each row's identity", async () => {
    // Paged by a value that changed: row 2 moved from the first page to the second.
    const load = (cursor: string | null): Promise<CursorPage<number>> =>
      Promise.resolve(cursor === null ? page([1, 2], "c1") : page([2, 3], null));
    const { result } = renderHook(() => useCursorPages("a", load, "", String));
    await waitFor(() => {
      expect(result.current.items).toEqual([1, 2]);
    });

    await act(() => result.current.loadMore());

    expect(result.current.items).toEqual([1, 2, 3]);
  });

  it("keeps the rows while a new order is read, then shows the new order", async () => {
    let order = "a";
    const { result, rerender } = renderHook(
      ({ by }) =>
        useCursorPages("k", () => Promise.resolve(page(by === "a" ? [1, 2] : [2, 1], null)), by),
      { initialProps: { by: order } },
    );
    await waitFor(() => {
      expect(result.current.items).toEqual([1, 2]);
    });

    order = "b";
    rerender({ by: order });

    expect(result.current.items).toEqual([1, 2]);
    expect(result.current.busy).toBe(true);
    await waitFor(() => {
      expect(result.current.items).toEqual([2, 1]);
    });
  });

  it("reads the first page, appends the next with its cursor and stops at the last", async () => {
    const load = vi.fn((cursor: string | null) =>
      Promise.resolve(cursor === null ? page([1, 2], "c1") : page([3], null)),
    );
    const { result } = renderHook(() => useCursorPages("a", load));

    expect(result.current.items).toBeUndefined();
    expect(result.current.busy).toBe(true);
    await waitFor(() => {
      expect(result.current.items).toEqual([1, 2]);
    });
    expect(result.current.hasMore).toBe(true);

    await act(() => result.current.loadMore());

    expect(load).toHaveBeenLastCalledWith("c1");
    expect(result.current.items).toEqual([1, 2, 3]);
    expect(result.current.hasMore).toBe(false);
    expect(result.current.busy).toBe(false);
  });

  it("starts again, without the old rows, when the key changes", async () => {
    const { result, rerender } = renderHook(
      ({ key }) => useCursorPages(key, (cursor) => Promise.resolve(page([key.length], cursor))),
      { initialProps: { key: "a" } },
    );
    await waitFor(() => {
      expect(result.current.items).toEqual([1]);
    });

    rerender({ key: "abc" });

    expect(result.current.items).toBeUndefined();
    await waitFor(() => {
      expect(result.current.items).toEqual([3]);
    });
  });

  it("says why the first page failed, and reads again on reload", async () => {
    let fail = true;
    const load = (): Promise<CursorPage<number>> =>
      fail
        ? Promise.reject(new ApiError(403, "ForbiddenError", "You may not read prod."))
        : Promise.resolve(page([7], null));
    const { result } = renderHook(() => useCursorPages("a", load));

    await waitFor(() => {
      expect(result.current.error).toBe("You may not read prod.");
    });
    expect(result.current.items).toBeUndefined();

    fail = false;
    act(() => {
      result.current.reload();
    });

    await waitFor(() => {
      expect(result.current.items).toEqual([7]);
    });
    expect(result.current.error).toBeNull();
  });

  it("keeps the rows and says why a later page failed", async () => {
    const load = (cursor: string | null): Promise<CursorPage<number>> =>
      cursor === null
        ? Promise.resolve(page([1], "c1"))
        : Promise.reject(new ApiError(500, "InternalError", "Try again in a moment."));
    const { result } = renderHook(() => useCursorPages("a", load));
    await waitFor(() => {
      expect(result.current.hasMore).toBe(true);
    });

    await act(() => result.current.loadMore());

    expect(result.current.items).toEqual([1]);
    expect(result.current.error).toBe("Try again in a moment.");
    expect(result.current.hasMore).toBe(true);
  });

  it("reads nothing more at the last page", async () => {
    const load = vi.fn(() => Promise.resolve(page([1], null)));
    const { result } = renderHook(() => useCursorPages("a", load));
    await waitFor(() => {
      expect(result.current.items).toEqual([1]);
    });

    await act(() => result.current.loadMore());

    expect(load).toHaveBeenCalledTimes(1);
    expect(result.current.items).toEqual([1]);
  });

  it("drops a next page, or its failure, that arrives for a key no longer shown", async () => {
    const late: Array<{ resolve: () => void; reject: () => void }> = [];
    const load =
      (key: string) =>
      (cursor: string | null): Promise<CursorPage<number>> =>
        key === "new"
          ? Promise.resolve(page([9], null))
          : cursor === null
            ? Promise.resolve(page([1], "c1"))
            : new Promise((resolve, reject) => {
                late.push({
                  resolve: () => {
                    resolve(page([2], null));
                  },
                  reject: () => {
                    reject(new ApiError(500, "InternalError", "Late."));
                  },
                });
              });
    const { result, rerender } = renderHook(({ key }) => useCursorPages(key, load(key)), {
      initialProps: { key: "old" },
    });
    await waitFor(() => {
      expect(result.current.hasMore).toBe(true);
    });
    const pending = [result.current.loadMore(), result.current.loadMore()];

    rerender({ key: "new" });
    await waitFor(() => {
      expect(result.current.items).toEqual([9]);
    });
    await act(async () => {
      late[0]?.resolve();
      late[1]?.reject();
      await Promise.allSettled(pending);
    });

    expect(late).toHaveLength(2);
    expect(result.current.items).toEqual([9]);
    expect(result.current.error).toBeNull();
  });

  it("drops a first page, or its failure, that arrives for a key no longer shown", async () => {
    let settle: Array<() => void> = [];
    const load = (key: string) => (): Promise<CursorPage<number>> =>
      key === "new"
        ? Promise.resolve(page([9], null))
        : new Promise((resolve, reject) => {
            settle.push(
              key === "a"
                ? () => {
                    resolve(page([1], null));
                  }
                : () => {
                    reject(new ApiError(500, "InternalError", "Late."));
                  },
            );
          });
    const { result, rerender } = renderHook(({ key }) => useCursorPages(key, load(key)), {
      initialProps: { key: "a" },
    });
    rerender({ key: "b" });
    rerender({ key: "new" });
    await waitFor(() => {
      expect(result.current.items).toEqual([9]);
    });

    await act(async () => {
      for (const done of settle) {
        done();
      }
      settle = [];
      await new Promise((resolve) => setTimeout(resolve, 10));
    });

    expect(result.current.items).toEqual([9]);
    expect(result.current.error).toBeNull();
  });

  it("says which status the server answered a failed read with", async () => {
    const { result } = renderHook(() =>
      useCursorPages("a", () => Promise.reject(new ApiError(422, "ValidationError", "Refused."))),
    );

    await waitFor(() => {
      expect(result.current.error).toBe("Refused.");
    });

    expect(result.current.status).toBe(422);
  });

  it("has no status for a failure that is not an answer, or for a read that works", async () => {
    const { result } = renderHook(() =>
      useCursorPages("a", () => Promise.reject(new Error("offline"))),
    );

    await waitFor(() => {
      expect(result.current.error).not.toBeNull();
    });

    expect(result.current.status).toBeUndefined();
  });

  it("has no status when the server could not be reached", async () => {
    const { result } = renderHook(() =>
      useCursorPages("a", () => Promise.reject(new ApiError(0, "NetworkError", "Offline."))),
    );

    await waitFor(() => {
      expect(result.current.error).not.toBeNull();
    });

    expect(result.current.status).toBeUndefined();
  });

  it("does not read again when the interface language changes", async () => {
    let reads = 0;
    const { result } = renderHook(() =>
      useCursorPages("a", () => {
        reads += 1;
        return Promise.resolve(page([1], null));
      }),
    );
    await waitFor(() => {
      expect(result.current.items).toEqual([1]);
    });

    try {
      await act(async () => {
        await i18next.changeLanguage("en-GB");
      });
    } finally {
      await act(async () => {
        await i18next.changeLanguage("en");
      });
    }

    expect(reads).toBe(1);
  });

  it("reads every page shown again after a saved language, never showing fewer rows", async () => {
    let offset = 0;
    const load = vi.fn((cursor: string | null) =>
      Promise.resolve(
        cursor === null
          ? page([1 + offset, 2 + offset], "c1")
          : page([3 + offset, 4 + offset], null),
      ),
    );
    const lengths: number[] = [];
    const { result } = renderHook(() => {
      const pages = useCursorPages("glossary", load, "", undefined, { followsTextLanguage: true });
      lengths.push(pages.items?.length ?? 0);
      return pages;
    });
    await waitFor(() => {
      expect(result.current.items).toEqual([1, 2]);
    });
    await act(() => result.current.loadMore());
    expect(result.current.items).toEqual([1, 2, 3, 4]);
    lengths.length = 0;

    offset = 10;
    act(() => {
      textLanguageSaved();
    });

    await waitFor(() => {
      expect(result.current.items).toEqual([11, 12, 13, 14]);
    });
    expect(Math.min(...lengths)).toBe(4);
    expect(load.mock.calls.map(([cursor]) => cursor)).toEqual([null, "c1", null, "c1"]);
    expect(result.current.hasMore).toBe(false);
    expect(result.current.textsStale).toBe(false);
  });

  it("keeps the rows with a quiet note when the read in the new language fails", async () => {
    let failing = false;
    const load = (cursor: string | null): Promise<CursorPage<number>> =>
      failing
        ? Promise.reject(new ApiError(502, "BadGateway", "Bad Gateway"))
        : Promise.resolve(cursor === null ? page([1, 2], "c1") : page([3], null));
    const { result } = renderHook(() =>
      useCursorPages("glossary", load, "", undefined, { followsTextLanguage: true }),
    );
    await waitFor(() => {
      expect(result.current.items).toEqual([1, 2]);
    });
    await act(() => result.current.loadMore());

    failing = true;
    act(() => {
      textLanguageSaved();
    });

    await waitFor(() => {
      expect(result.current.textsStale).toBe(true);
    });
    expect(result.current.items).toEqual([1, 2, 3]);
    expect(result.current.error).toBeNull();
    expect(result.current.busy).toBe(false);
  });

  it("reads from the start when a language is saved before the first page arrived", async () => {
    let answer: (page: CursorPage<number>) => void = () => undefined;
    const load = vi.fn(
      (): Promise<CursorPage<number>> =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    const { result } = renderHook(() =>
      useCursorPages("glossary", load, "", undefined, { followsTextLanguage: true }),
    );
    expect(load).toHaveBeenCalledTimes(1);

    act(() => {
      textLanguageSaved();
    });

    await waitFor(() => {
      expect(load).toHaveBeenCalledTimes(2);
    });
    await act(async () => {
      answer(page([1], null));
      await Promise.resolve();
    });
    expect(result.current.items).toEqual([1]);
  });
});
