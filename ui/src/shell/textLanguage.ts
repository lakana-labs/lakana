/**
 * The signal that the person saved another language of table and column texts: the reads of the
 * open page that show catalog texts read again, so the new language shows without a reload.
 *
 * @remarks
 * The server answers in the stored language, so a read again is the same request. Only readers
 * that show catalog texts opt in (`followsTextLanguage` on `useResource`, `useCursorPages` and
 * `useRecordedRead`; `useTablePages` always): the table page while it shows no view's SQL, the
 * Catalog's list, the Glossary and a term, and the search's results. Every other read, the audited
 * ones (a view's SQL and a project file's text, `SOURCE_VIEWED`; the audit log and the raw files,
 * `ACTIVITY_VIEWED`) and the history lists among them, is never read again for a save, so a save
 * records nothing in the audit log.
 * @packageDocumentation
 */
import { useState, useSyncExternalStore } from "react";

let saves = 0;
const listeners = new Set<() => void>();

/**
 * Says that a new language of table and column texts was saved.
 */
export function textLanguageSaved(): void {
  saves += 1;
  for (const listener of listeners) {
    listener();
  }
}

/**
 * Subscribes to the saves.
 *
 * @param listener - Called after each save.
 * @returns The way to unsubscribe.
 */
function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * The count of saves so far.
 *
 * @returns The count.
 */
function current(): number {
  return saves;
}

/**
 * How many times a language of table and column texts was saved since the interface started: a
 * read that shows catalog texts lists it among its dependencies, to read again after a save.
 *
 * @returns The count.
 */
export function useTextLanguageSaves(): number {
  return useSyncExternalStore(subscribe, current, current);
}

/**
 * The count of saves a read depends on: it moves on only while the read follows the language, and
 * stays where it is otherwise. A read that stops following it (a table page that turns out to
 * show a view's SQL) so keeps the count it was made with, and is not made again.
 *
 * @param follows - Whether the read shows catalog texts and is made again after a save.
 * @returns The count to list among the read's dependencies.
 */
export function useFollowedTextLanguage(follows: boolean): number {
  const saves = useTextLanguageSaves();
  const [followed, setFollowed] = useState(saves);
  if (follows && followed !== saves) {
    setFollowed(saves);
  }
  return followed;
}
