/**
 * A state the server names from a list that grows, as a pill.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";

import { StatusLabel } from "./StatusLabel";
import { statusOf, type StatusKind } from "./status";

/** Properties of {@link ServerState}. */
export interface ServerStateProps {
  /** The state of each value the interface knows. */
  readonly glyphs: Readonly<Partial<Record<string, StatusKind>>>;
  /** The word of a known value. */
  readonly word: (value: string) => string;
  /** The value as the server sent it. */
  readonly value: string;
}

/**
 * Shows a server value as a state: a known one with its glyph and its word, one a newer server
 * sends as `other`, named by the value as sent.
 *
 * @param props - The map, the word and the value.
 * @param props.glyphs - The state of each value the interface knows.
 * @param props.word - The word of a known value.
 * @param props.value - The value as the server sent it.
 * @returns The pill.
 */
export function ServerState({ glyphs, word, value }: ServerStateProps): JSX.Element {
  const kind = statusOf(glyphs, value);
  return kind === "other" ? (
    <StatusLabel kind={kind} value={value} />
  ) : (
    <StatusLabel kind={kind} label={word(value)} />
  );
}
