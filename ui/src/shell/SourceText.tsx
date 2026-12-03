/**
 * A file's text in its own scrolling region: one line per row with a number screen readers skip,
 * one line marked when the caller names it. Defined in shows a table's defining file with it, and
 * a project version's page the SQL of one asset or check.
 *
 * @packageDocumentation
 */
import { type JSX, useEffect, useRef } from "react";

import "./sourceText.css";
import { VisibleText } from "./VisibleText";

/** Properties of {@link SourceText}. */
export interface SourceTextProps {
  /** The file's text. */
  readonly content: string;
  /** The region's name, in the caller's words, such as "The file's text". */
  readonly label: string;
  /** The line to mark and scroll into view; none when null or absent. */
  readonly line?: number | null;
}

/**
 * The file's text in its own scrolling region that takes a tab stop: one line per row with a
 * number screen readers skip, the line given marked and scrolled into view, every character
 * through {@link VisibleText}.
 *
 * @param props - The text, the region's name and the line.
 * @param props.content - The file's text.
 * @param props.label - The region's name.
 * @param props.line - The line to mark; none when null or absent.
 * @returns The text.
 */
export function SourceText({ content, label, line = null }: SourceTextProps): JSX.Element {
  const marked = useRef<HTMLElement>(null);
  useEffect(() => {
    marked.current?.scrollIntoView({ block: "center" });
  }, []);
  const lines = content.endsWith("\n") ? content.slice(0, -1).split("\n") : content.split("\n");
  return (
    <pre
      className="source-text"
      role="region"
      aria-label={label}
      // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
    >
      <code>
        {lines.map((text, index) => {
          const number = index + 1;
          const parts = (
            <>
              <span className="line-number" aria-hidden="true">
                {number}
              </span>
              <VisibleText text={text} />
              {"\n"}
            </>
          );
          return number === line ? (
            <mark key={number} ref={marked}>
              {parts}
            </mark>
          ) : (
            <span key={number}>{parts}</span>
          );
        })}
      </code>
    </pre>
  );
}
