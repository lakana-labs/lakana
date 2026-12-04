/**
 * The field a name is typed into before something that cannot be taken back: deleting an
 * environment or its files, removing a package index.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { Input, Label, TextField } from "react-aria-components";

/** Properties of {@link TypedName}. */
interface TypedNameProps {
  /** Its label, naming what to type. */
  readonly label: string;
  /** What was typed. */
  readonly value: string;
  /** Called with what is typed. */
  readonly onChange: (value: string) => void;
}

/**
 * The field the name is typed into before something that cannot be taken back.
 *
 * @param props - The label, the value and the handler.
 * @param props.label - Its label.
 * @param props.value - What was typed.
 * @param props.onChange - Called with what is typed.
 * @returns The field.
 */
export function TypedName({ label, value, onChange }: TypedNameProps): JSX.Element {
  return (
    <TextField className="field" value={value} onChange={onChange}>
      <Label>{label}</Label>
      <Input autoComplete="off" spellCheck={false} />
    </TextField>
  );
}
