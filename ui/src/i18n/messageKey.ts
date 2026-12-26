/**
 * The type of a translation key that is passed on.
 *
 * @packageDocumentation
 */

/**
 * A translation key, or the prefix of some, that one part of the interface gives to another: a
 * heading's, a list's strings. It is a text to TypeScript; the lint rule `lakana/open-values` checks
 * that whatever is given to it is written in the code, so a value the server sent never becomes a
 * key. Take a server value as `string` and word it with `wordFor` instead.
 */
export type MessageKey = string;
