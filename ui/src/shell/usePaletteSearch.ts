/**
 * The palette's search: the top matches per kind for the text typed, in the environment the page
 * is about.
 *
 * @packageDocumentation
 */
import i18next from "i18next";
import { useEffect, useState } from "react";
import { useLocation } from "react-router";

import { ApiError } from "../api/client";
import { currentEnvironment } from "../search/currentEnvironment";
import type { PaletteMatches } from "../search/paletteSearch";
import { MIN_SEARCH } from "../search/searchPath";
import { rememberSearchEnvironment, useSearchEnvironment } from "../search/useSearchEnvironment";
import { problemText } from "../sign-in/messages";

// How long typing must pause before a search is sent; as on the results page.
const SEARCH_PAUSE_MS = 250;

/** What the palette knows of its search. */
export type PaletteSearch =
  | { readonly state: "idle" }
  | { readonly state: "waiting"; readonly environment: string }
  | {
      readonly state: "found";
      readonly matches: PaletteMatches;
      /** The search module, loaded with the first text, for showing the matches. */
      readonly module: typeof import("../search/paletteSearch");
    }
  | {
      readonly state: "failed";
      readonly environment: string;
      /** The server's sentence for a refusal (a 4xx); null for an error the person cannot fix. */
      readonly refusal: string | null;
    };

/** The state of a search that has an answer, and the text and environment it answers. */
interface Answer {
  /** The environment searched. */
  readonly environment: string;
  /** The text searched. */
  readonly q: string;
  /** The found or failed state. */
  readonly state: PaletteSearch;
}

/** The state before there is anything to search. */
const IDLE: PaletteSearch = { state: "idle" };

/**
 * Searches for the typed text once typing pauses. The search module loads with the first text of
 * two characters. A newer text aborts the older request and only its answer is kept; a change of
 * the interface language searches nothing again.
 *
 * @param query - What is typed.
 * @returns The state of the search.
 */
export function usePaletteSearch(query: string): PaletteSearch {
  const { pathname, search } = useLocation();
  const q = query.trim();
  const asked = currentEnvironment(pathname, search);
  // The list of environments is read only when the address names none and a text needs one.
  const { environment } = useSearchEnvironment(asked, asked === null && q.length >= MIN_SEARCH);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const searching = environment !== null && q.length >= MIN_SEARCH;
  useEffect(() => {
    if (environment === null || q.length < MIN_SEARCH) {
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      rememberSearchEnvironment(environment);
      void import("../search/paletteSearch")
        .then(async (module) => ({
          module,
          matches: await module.findForPalette(environment, q, controller.signal),
        }))
        .then(({ module, matches }) => {
          if (!controller.signal.aborted) {
            setAnswer({ environment, q, state: { state: "found", matches, module } });
          }
        })
        .catch((error: unknown) => {
          if (!controller.signal.aborted) {
            const refused = error instanceof ApiError && error.status >= 400 && error.status < 500;
            const refusal = refused ? problemText(i18next.t, error) : null;
            setAnswer({ environment, q, state: { state: "failed", environment, refusal } });
          }
        });
    }, SEARCH_PAUSE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [environment, q]);
  if (!searching) {
    return IDLE;
  }
  return answer?.environment === environment && answer.q === q
    ? answer.state
    : { state: "waiting", environment };
}
