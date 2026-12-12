/**
 * The text of a search field whose words live in the address.
 *
 * @packageDocumentation
 */
import { useState } from "react";

/**
 * The text typed in a search field that follows the address: what the person types is kept
 * until the screen writes it to the address, and a new value of the address (Back, Forward, a
 * link) replaces it, so a pending write never puts the old words back.
 *
 * @param words - The words the address holds.
 * @returns The text in the field and the way to set it.
 */
export function useTypedText(words: string): [string, (text: string) => void] {
  const [typed, setTyped] = useState(words);
  const [typedFor, setTypedFor] = useState(words);
  if (typedFor !== words) {
    setTypedFor(words);
    setTyped(words);
  }
  return [typed, setTyped];
}
