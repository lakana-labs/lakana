/**
 * The Glossary view: an environment's business terms, each opening its page, searched by the
 * Catalog's field. It lists the whole environment, whichever namespace the address names.
 *
 * @packageDocumentation
 */
import "./glossary.css";

import type { JSX } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { listTerms } from "../../api";
import { KEEP_A_GLOSSARY_URL } from "../../shell/docs";
import { markedName, markedText, VisibleText } from "../../shell/VisibleText";
import { openFromCell } from "../cells";
import { catalogPath, termPath } from "../paths";
import { DEFAULT_VIEW } from "../view";
import { useCursorPages } from "../views/useCursorPages";
import { ViewList } from "../views/ViewList";
import "./glossaryStrings";

/** Properties of {@link GlossaryView}. */
export interface GlossaryViewProps {
  /** The environment. */
  readonly environment: string;
  /** The search text from the address; empty for none. */
  readonly q: string;
}

/**
 * Renders the list. A text the server refuses is shown as its sentence, an environment that is
 * gone as a sentence with the way back to all tables; any other failure is the list's error
 * state with Try again. A change of the interface language reads nothing again.
 *
 * @param props - The environment and the search text.
 * @param props.environment - The environment.
 * @param props.q - The search text.
 * @returns The view.
 */
export function GlossaryView({ environment, q }: GlossaryViewProps): JSX.Element {
  const { t } = useTranslation();
  const pages = useCursorPages(
    `${environment}\u0000${q}`,
    (cursor) => listTerms(environment, q, cursor),
    "",
    (term) => term.key,
    { followsTextLanguage: true },
  );
  const rows = pages.items ?? [];
  const named = markedName(environment);
  const purpose = (
    <p className="page-purpose">{t("catalog.glossary.purpose", { environment: named })}</p>
  );
  // Only an answer of the server is a refusal; a failure to reach it is the error state.
  if (pages.items === undefined && pages.error !== null && pages.status === 422) {
    return (
      <div className="glossary-view">
        {purpose}
        <p className="step-error" role="alert">
          {pages.error}
        </p>
      </div>
    );
  }
  if (pages.items === undefined && pages.error !== null && pages.status === 404) {
    return (
      <div className="glossary-view">
        {purpose}
        <div className="empty">
          <p>{t("catalog.glossary.gone", { environment: named })}</p>
          <Link className="button" to={catalogPath(DEFAULT_VIEW)}>
            {t("catalog.showAll")}
          </Link>
        </div>
      </div>
    );
  }
  return (
    <div className="glossary-view">
      {purpose}
      <ViewList
        pages={pages}
        rowCount={rows.length}
        empty={
          q === ""
            ? t("catalog.glossary.empty", { environment: named })
            : t("catalog.glossary.noMatch", { environment: named, q: markedText(q) })
        }
        emptyNext={
          q === "" && (
            <p>
              {t("catalog.glossary.emptyNext")}{" "}
              <a href={KEEP_A_GLOSSARY_URL} target="_blank" rel="noreferrer">
                {t("catalog.glossary.howTo")}
                <span className="visually-hidden"> {t("home.newTab")}</span>
              </a>
            </p>
          )
        }
        region={t("catalog.glossary.region")}
        rowsOpen
        scroll="glossary-scroll"
        head={
          <tr>
            <th scope="col">{t("catalog.glossary.columns.term")}</th>
            <th scope="col">{t("catalog.glossary.columns.definition")}</th>
            <th scope="col">{t("catalog.glossary.columns.owner")}</th>
            <th scope="col">
              <span className="visually-hidden">{t("catalog.glossary.columns.open")}</span>
            </th>
          </tr>
        }
      >
        {rows.map((term) => (
          <tr key={term.key} onClick={openFromCell}>
            <td>
              <Link className="row-name" to={termPath(environment, term.key)}>
                <VisibleText text={term.name} name />
              </Link>
              <span className="second">
                <VisibleText text={term.key} name />
              </span>
            </td>
            <td>
              <span className="glossary-definition">
                <VisibleText text={term.definition} />
              </span>
            </td>
            <td>
              <VisibleText text={term.owner} />
            </td>
            <td>
              <span className="chevron" aria-hidden="true">
                ›
              </span>
            </td>
          </tr>
        ))}
      </ViewList>
    </div>
  );
}
