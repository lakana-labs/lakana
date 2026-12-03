/**
 * The palette's search, loaded on the first text of two characters: the call and what it shows a
 * hit with, so the first load of the interface holds none of it.
 *
 * @packageDocumentation
 */
import { SEARCH_KINDS, type SearchKindOut, searchKinds } from "../api/search";
import "./searchStrings";

// Used through the loaded module (`usePaletteSearch`'s `module`), which knip cannot follow.
/** @public */
export { HitText } from "./HitText";
/** @public */
export { hitPath } from "./hitPath";
/** @public */
export { searchPath } from "./searchPath";

/** How many hits of each kind the palette shows. */
const PER_KIND = 3;

/** What the palette shows for a text. */
export interface PaletteMatches {
  /** The environment searched. */
  readonly environment: string;
  /** The text searched. */
  readonly q: string;
  /** The kinds searched with a hit, in the order of every screen. */
  readonly groups: readonly SearchKindOut[];
  /** The sum of the groups' counts. */
  readonly total: number;
  /** Whether any group's count means "at least". */
  readonly capped: boolean;
}

/**
 * Reads the first matches of every kind. A kind the server did not search, and one without a
 * hit, are left out.
 *
 * @param environment - The environment.
 * @param q - The text.
 * @param signal - Cancels the read once a newer text is typed.
 * @returns The matches.
 * @throws {ApiError} for a refusal or a failure of the server.
 */
export async function findForPalette(
  environment: string,
  q: string,
  signal: AbortSignal,
): Promise<PaletteMatches> {
  const { kinds } = await searchKinds(environment, q, PER_KIND, signal);
  const groups = SEARCH_KINDS.flatMap((kind) =>
    kinds.filter((group) => group.kind === kind && group.searched && group.results.length > 0),
  );
  return {
    environment,
    q,
    groups,
    total: groups.reduce((sum, group) => sum + group.count, 0),
    capped: groups.some((group) => group.capped),
  };
}
