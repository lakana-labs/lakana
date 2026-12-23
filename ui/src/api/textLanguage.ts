/**
 * The language of table and column texts: the choices the catalog has texts in, and the person's
 * stored preference, which the lakana command line shares.
 *
 * @packageDocumentation
 */
import { api } from "./client";

/** What `GET /api/v1/tables/languages` answers. */
export interface CatalogLanguagesOut {
  /** The instance's main language, which every text falls back to. */
  readonly main_language: string;
  /** The languages the reader's tables and glossary terms have texts in, sorted. */
  readonly items: readonly string[];
}

/** What `GET` and `PATCH /api/v1/whoami` answer, as far as the language goes. */
interface LanguageOwner {
  /** The stored language, or null for Automatic. */
  readonly language?: string | null;
}

/**
 * Reads the languages the catalog has texts in, for the languages the person may read; the
 * stored preference decides the language of this read as for any other, so no `lang` is sent.
 *
 * @returns The main language and the languages, sorted, the main one among them.
 * @throws {ApiError} for a refusal or an unreachable server.
 */
export async function getCatalogLanguages(): Promise<CatalogLanguagesOut> {
  return api.request<CatalogLanguagesOut>("GET", "/api/v1/tables/languages?limit=1000");
}

/**
 * Reads the language stored for the person, fresh: the command line may have changed it.
 *
 * @returns The language tag, or null for Automatic.
 * @throws {ApiError} for a refusal or an unreachable server.
 */
export async function getTextLanguage(): Promise<string | null> {
  const me = await api.request<LanguageOwner>("GET", "/api/v1/whoami");
  return me.language ?? null;
}

/**
 * Stores the language of table and column texts for the person. Needs no passkey touch.
 *
 * @param language - The language tag, or null for Automatic.
 * @returns The language now stored.
 * @throws {ApiError} 422 for a value that is not a language tag, 403 for a token.
 */
export async function setTextLanguage(language: string | null): Promise<string | null> {
  const me = await api.request<LanguageOwner>("PATCH", "/api/v1/whoami", { language });
  return me.language ?? null;
}
