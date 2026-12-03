/**
 * The glossary terms a table or a column names, each a link to the term's page. It imports only
 * the paths and the visible-text display, so the table page keeps the glossary's own code out of
 * its chunk.
 *
 * @packageDocumentation
 */
import { Fragment, type JSX } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { VisibleText } from "../../shell/VisibleText";
import { termPath } from "../paths";

/** Properties of {@link TermLinks}. */
export interface TermLinksProps {
  /** The environment the terms' pages are in. */
  readonly environment: string;
  /** The terms to name: each one's key and name. */
  readonly terms: readonly { readonly key: string; readonly name: string }[];
}

/**
 * The terms by name, in a row separated by commas, each a link to its page.
 *
 * @param props - The environment and the terms.
 * @param props.environment - The environment the terms' pages are in.
 * @param props.terms - The terms.
 * @returns The links, or nothing for no term.
 */
export function TermLinks({ environment, terms }: TermLinksProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <>
      {terms.map((term, index) => (
        <Fragment key={term.key}>
          {index > 0 && t("catalog.glossary.separator")}
          <Link to={termPath(environment, term.key)}>
            <VisibleText text={term.name} name />
          </Link>
        </Fragment>
      ))}
    </>
  );
}
