import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useRecordedRead } from "./useRecordedRead";

describe("useRecordedRead", () => {
  it("reads once under StrictMode and on a new render, anew on Try again and for a new read", async () => {
    const first = vi.fn(() => Promise.resolve("SELECT 1"));
    const second = vi.fn(() => Promise.resolve("SELECT 2"));
    const { result, rerender } = renderHook(({ read }) => useRecordedRead(read), {
      initialProps: { read: first },
      reactStrictMode: true,
    });

    await waitFor(() => {
      expect(result.current.data).toBe("SELECT 1");
    });
    rerender({ read: first });
    expect(first).toHaveBeenCalledTimes(1);

    act(() => {
      result.current.reload();
    });
    await waitFor(() => {
      expect(first).toHaveBeenCalledTimes(2);
    });

    rerender({ read: second });
    await waitFor(() => {
      expect(result.current.data).toBe("SELECT 2");
    });
    expect(second).toHaveBeenCalledTimes(1);
  });
});
