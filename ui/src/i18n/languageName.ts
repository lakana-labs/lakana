/**
 * Names a language tag in the interface's language.
 *
 * @packageDocumentation
 */

/**
 * Names a language in the interface's language.
 *
 * @param tag - The language tag, such as `de`.
 * @param uiLanguage - The interface's language.
 * @returns The name, such as "German", or the tag itself when the browser does not know it.
 */
export function languageName(tag: string, uiLanguage: string): string {
  try {
    // With the default fallback, `of` answers the tag itself for a language it has no name for.
    return String(new Intl.DisplayNames([uiLanguage], { type: "language" }).of(tag));
  } catch {
    return tag;
  }
}
