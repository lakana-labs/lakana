/**
 * A state as a small pill: its glyph with its word beside it.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import { VisibleText } from "../shell/VisibleText";
import { StatusGlyph } from "./StatusGlyph";
import type { StatusKind } from "./status";

/** Properties of {@link StatusLabel}. */
export interface StatusLabelProps {
  /** The state to show. */
  kind: StatusKind;
  /**
   * The words to name it with, such as "Deploy failed" for a failed deploy; the state's own word
   * when absent. The glyph and the tint stay the state's.
   */
  label?: string;
  /**
   * The server's own value, the word of an `other` state: a value the interface does not know is
   * named as the server sent it, its hidden characters marked.
   */
  value?: string;
}

/**
 * The tint of each state's pill (`.pill-*` in `shell/screen.css`): the state's own colour where it
 * has one, a hairline where it has none to claim.
 */
export const PILL_TONES: Readonly<
  Record<StatusKind, "ok" | "bad" | "warn" | "accent" | "neutral">
> = {
  succeeded: "ok",
  failed: "bad",
  warning: "warn",
  running: "accent",
  queued: "neutral",
  "upstream-failed": "neutral",
  cancelled: "neutral",
  other: "neutral",
};

/**
 * Shows the glyph and the translated word of a state, as a small pill tinted for the state. The
 * shape and the word carry the state; the tint only repeats it.
 *
 * @param props - The state and, optionally, its words.
 * @param props.kind - The state to show.
 * @param props.label - The words to name it with instead of the state's own.
 * @param props.value - The server's value, the word of an `other` state.
 * @returns The pill.
 */
export function StatusLabel({ kind, label, value }: StatusLabelProps): JSX.Element {
  const { t } = useTranslation();
  let word: JSX.Element | string = label ?? t(`status.${kind}`);
  if (label === undefined && kind === "other" && value !== undefined) {
    word = <VisibleText text={value} />;
  }
  return (
    <span className={`status-label pill pill-${PILL_TONES[kind]}`}>
      <StatusGlyph kind={kind} size={12} />
      <span>{word}</span>
    </span>
  );
}
