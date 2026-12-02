/**
 * A table's dotted name, as a link to its page when there is one.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { Link } from "react-router";

import { VisibleText } from "../../shell/VisibleText";
import { splitDotted, tablePath } from "../paths";

/** Properties of {@link TableName}. */
export interface TableNameProps {
  /** The environment the link stays in. */
  readonly environment: string;
  /** The table's dotted name. */
  readonly dotted: string;
  /** Whether the table exists; a table that does not has no page to link to. */
  readonly exists: boolean;
}

/**
 * A table's dotted name, linked to its page when it exists and has a name that can be split.
 *
 * @param props - The table.
 * @param props.environment - The environment the link stays in.
 * @param props.dotted - The table's dotted name.
 * @param props.exists - Whether the table exists.
 * @returns The link, or the name as text.
 */
export function TableName({ environment, dotted, exists }: TableNameProps): JSX.Element {
  const parts = splitDotted(dotted);
  const name = <VisibleText text={dotted} breakable name />;
  return exists && parts !== null ? (
    <Link to={tablePath(environment, parts.namespace, parts.name)}>{name}</Link>
  ) : (
    name
  );
}
