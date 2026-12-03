/**
 * One fact of a job, a run or a task: a term and its answer.
 *
 * @remarks
 * A module of its own, so the run and task pages, which list facts too, do not load the job's
 * facts (with Send a test) with them.
 * @packageDocumentation
 */
import type { JSX, ReactNode } from "react";

/** Properties of {@link Fact}. */
export interface FactProps {
  /** The term. */
  readonly term: string;
  /** The answer. */
  readonly children: ReactNode;
}

/**
 * One term of a description list and its answer, which goes under the term on a narrow screen.
 *
 * @param props - The term and the answer.
 * @param props.term - The term.
 * @param props.children - The answer.
 * @returns The pair.
 */
export function Fact({ term, children }: FactProps): JSX.Element {
  return (
    <div className="jobs-fact">
      <dt>{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}
