/**
 * The environment the search page and the palette search: the one asked for, else the one last
 * searched in this browser, else the first the person may read.
 *
 * @packageDocumentation
 */
import { type EnvironmentChoice, listEnvironments } from "../api/environments";
import { readRemembered, writeRemembered } from "../shell/remembered";
import { useRecordedRead } from "../shell/useRecordedRead";

/** The storage key of the environment last searched in this browser. */
const SEARCH_ENVIRONMENT_KEY = "lakana.search.environment";

/** What {@link useSearchEnvironment} hands back. */
export interface SearchEnvironment {
  /** The environment to search; null until the list is read, and when the person may read none. */
  readonly environment: string | null;
  /** The environments the person may read; null until they are read. */
  readonly environments: readonly EnvironmentChoice[] | null;
  /** The cause and next step when the list could not be read, else null. */
  readonly failed: string | null;
  /** Reads the list again. */
  readonly reload: () => void;
}

/**
 * Keeps the environment last searched, for the next search without one.
 *
 * @param environment - The environment.
 */
export function rememberSearchEnvironment(environment: string): void {
  writeRemembered(SEARCH_ENVIRONMENT_KEY, environment);
}

/**
 * Chooses the environment to search. The list is read once per mount, StrictMode and a change of
 * language included; an asked environment is taken as it is, listed or not, since the server
 * decides what the person may read.
 *
 * @param asked - The environment the address names; null for none.
 * @returns The environment, the list and why the list failed.
 */
export function useSearchEnvironment(asked: string | null): SearchEnvironment {
  const list = useRecordedRead(listEnvironments);
  const environments = list.data ?? null;
  const remembered = readRemembered(SEARCH_ENVIRONMENT_KEY);
  let environment = asked;
  if (environment === null && environments !== null) {
    environment =
      environments.find((choice) => choice.name === remembered)?.name ??
      environments[0]?.name ??
      null;
  }
  return {
    environment,
    environments,
    failed: environments === null ? list.error : null,
    reload: list.reload,
  };
}
