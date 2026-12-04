/**
 * Reads something whose every read the server records in the audit log (a project file's text),
 * once per open of the view that shows it.
 *
 * @packageDocumentation
 */
import { useCallback, useRef } from "react";

import { useTextLanguageSaves } from "./textLanguage";
import { type Resource, useResource } from "./useResource";

/** Options of {@link useRecordedRead}. */
export interface RecordedReadOptions {
  /**
   * Whether what is read holds catalog texts (a glossary term, search results), so a saved
   * language of table and column texts reads it anew. Leave it out for a read the server records
   * in the audit log (a project file's text): it is read once per open, whatever the language.
   */
  readonly followsTextLanguage?: boolean;
}

/**
 * Reads with `read` once and keeps the answer, or the failure, for as long as the view stays
 * open: StrictMode's second effect, a language switch or any other new run of the effect gets the
 * same promise, so the server records one read. Only Try again (`reload`), a new `read` and,
 * with `followsTextLanguage`, a saved language of table and column texts read anew.
 *
 * @template T - What is read.
 * @param read - Reads it; keep it stable (`useCallback`), as for {@link useResource}.
 * @param options - Whether a saved language of table and column texts reads anew.
 * @returns What {@link useResource} returns, `reload` reading anew.
 */
export function useRecordedRead<T>(
  read: () => Promise<T>,
  options: RecordedReadOptions = {},
): Resource<T> {
  const saves = useTextLanguageSaves();
  const language = options.followsTextLanguage === true ? saves : 0;
  const kept = useRef<{
    read: () => Promise<T>;
    language: number;
    answer: Promise<T>;
  } | null>(null);
  const load = useCallback((): Promise<T> => {
    if (kept.current?.read !== read || kept.current.language !== language) {
      kept.current = { read, language, answer: read() };
    }
    return kept.current.answer;
  }, [read, language]);
  const resource = useResource(load);
  const { reload } = resource;
  const again = useCallback(() => {
    kept.current = null;
    reload();
  }, [reload]);
  return { ...resource, reload: again };
}
