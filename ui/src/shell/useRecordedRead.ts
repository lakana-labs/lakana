/**
 * Reads something whose every read the server records in the audit log (a project file's text),
 * once per open of the view that shows it.
 *
 * @packageDocumentation
 */
import { useCallback, useRef } from "react";

import { type Resource, useResource } from "./useResource";

/**
 * Reads with `read` once and keeps the answer, or the failure, for as long as the view stays
 * open: StrictMode's second effect, a language switch or any other new run of the effect gets the
 * same promise, so the server records one read. Only Try again (`reload`) and a new `read` read
 * anew.
 *
 * @template T - What is read.
 * @param read - Reads it; keep it stable (`useCallback`), as for {@link useResource}.
 * @returns What {@link useResource} returns, `reload` reading anew.
 */
export function useRecordedRead<T>(read: () => Promise<T>): Resource<T> {
  const kept = useRef<{ read: () => Promise<T>; answer: Promise<T> } | null>(null);
  const load = useCallback((): Promise<T> => {
    if (kept.current?.read !== read) {
      kept.current = { read, answer: read() };
    }
    return kept.current.answer;
  }, [read]);
  const resource = useResource(load);
  const { reload } = resource;
  const again = useCallback(() => {
    kept.current = null;
    reload();
  }, [reload]);
  return { ...resource, reload: again };
}
