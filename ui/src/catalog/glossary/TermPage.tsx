/**
 * A glossary term's page: its definition and facts, and the tables and columns it describes
 * that the reader may see.
 *
 * @packageDocumentation
 */
import "./glossary.css";

import { type JSX, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { getTerm, type RelatedTermOut, type TermLinkOut } from "../../api";
import { wordFor } from "../../i18n/serverWord";
import { markedName, VisibleText } from "../../shell/VisibleText";
import { Page } from "../../shell/Page";
import { useRecordedRead } from "../../shell/useRecordedRead";
import { openFromCell } from "../cells";
import { ReadFailed } from "../ReadFailed";
import { catalogPath, glossaryPath, splitDotted, tablePath, termPath } from "../paths";
import { DEFAULT_VIEW } from "../view";
import "./glossaryStrings";

/** Properties of {@link TermPage}. */
export interface TermPageProps {
  /** The environment the address names. */
  readonly environment: string;
  /** The term's key the address names. */
  readonly termKey: string;
}

/** Properties of {@link UseRow}. */
interface UseRowProps {
  /** The environment. */
  readonly environment: string;
  /** The link. */
  readonly link: TermLinkOut;
}

/**
 * One table, column or measure the term is attached to: a link to its place, or plain text with
 * the reason in words when the table or column is gone.
 *
 * @param props - The environment and the link.
 * @param props.environment - The environment.
 * @param props.link - The link.
 * @returns The row.
 */
function UseRow({ environment, link }: UseRowProps): JSX.Element {
  const { t } = useTranslation();
  const split = splitDotted(link.table);
  const gone = link.missing
    ? t(
        link.column === null
          ? "catalog.glossary.term.tableGone"
          : "catalog.glossary.term.columnGone",
        {
          environment: markedName(environment),
        },
      )
    : null;
  const name = <VisibleText text={link.table} name />;
  const open = !link.missing && split !== null;
  return (
    <tr onClick={open ? openFromCell : undefined}>
      <td>
        {open ? (
          <Link
            className="row-name"
            to={tablePath(
              environment,
              split.namespace,
              split.name,
              link.kind === "table" ? "overview" : "columns",
            )}
          >
            {name}
          </Link>
        ) : (
          <span className="row-name">{name}</span>
        )}
        {link.column !== null && (
          <span className="second">
            <VisibleText text={link.column} name />
          </span>
        )}
        {gone !== null && <span className="term-quiet"> {gone}</span>}
      </td>
      <td>{wordFor(t, `catalog.glossary.kinds.${link.kind}`, link.kind)}</td>
      <td>
        {open && (
          <span className="chevron" aria-hidden="true">
            ›
          </span>
        )}
      </td>
    </tr>
  );
}

/** Properties of {@link RelatedTerms}. */
interface RelatedTermsProps {
  /** The environment. */
  readonly environment: string;
  /** The terms to name, by key; a missing one has no name and no page. */
  readonly terms: readonly RelatedTermOut[];
}

/**
 * Terms by name, each a link to its page; one that does not exist is text with the reason.
 *
 * @param props - The environment and the terms.
 * @param props.environment - The environment.
 * @param props.terms - The terms.
 * @returns The list, or "None" for no term.
 */
function RelatedTerms({ environment, terms }: RelatedTermsProps): JSX.Element {
  const { t } = useTranslation();
  if (terms.length === 0) {
    return <>{t("catalog.glossary.term.none")}</>;
  }
  return (
    <ul className="term-inline">
      {terms.map((term) => (
        <li key={term.key}>
          {term.missing ? (
            <>
              <VisibleText text={term.key} name />{" "}
              <span className="term-quiet">({t("catalog.glossary.term.notInGlossary")})</span>
            </>
          ) : (
            <Link to={termPath(environment, term.key)}>
              <VisibleText text={term.name ?? term.key} name />
            </Link>
          )}
        </li>
      ))}
    </ul>
  );
}

/**
 * Reads the term once and shows it, or says why it cannot be shown: a term the environment does
 * not have (404) with the way back to the glossary, the server's sentence for a key it refuses
 * (422), else the error state with Try again.
 *
 * @param props - The environment and the key.
 * @param props.environment - The environment.
 * @param props.termKey - The term's key.
 * @returns The page.
 */
export default function TermPage({ environment, termKey }: TermPageProps): JSX.Element {
  const { t } = useTranslation();
  const resource = useRecordedRead(
    useCallback(() => getTerm(environment, termKey), [environment, termKey]),
    { followsTextLanguage: true },
  );
  const term = resource.data;
  const trail = [
    { to: catalogPath(DEFAULT_VIEW), label: t("areas.catalog.name") },
    {
      to: glossaryPath(environment),
      label: t("catalog.glossary.trail", { environment: markedName(environment) }),
    },
  ];
  const status = resource.failure?.status;
  let body: JSX.Element;
  if (term !== undefined) {
    body = (
      <div className="panel-stack">
        <section className="flat-panel" aria-labelledby="term-definition-title">
          <div className="panel-head">
            <h2 className="panel-title" id="term-definition-title">
              {t("catalog.glossary.term.definition")}
            </h2>
          </div>
          <p className="term-definition">
            <VisibleText text={term.definition} />
          </p>
          <dl className="fact-list">
            <dt>{t("catalog.glossary.term.synonyms")}</dt>
            <dd>
              {term.synonyms.length === 0 ? (
                t("catalog.glossary.term.none")
              ) : (
                <VisibleText text={term.synonyms.join(", ")} />
              )}
            </dd>
            <dt>{t("catalog.glossary.term.owner")}</dt>
            <dd>
              <VisibleText text={term.owner} />
            </dd>
            <dt>{t("catalog.glossary.term.repository")}</dt>
            <dd>
              <VisibleText text={term.repository} />
            </dd>
            <dt>{t("catalog.glossary.term.related")}</dt>
            <dd>
              <RelatedTerms environment={environment} terms={term.related} />
            </dd>
            <dt>{t("catalog.glossary.term.relatedBy")}</dt>
            <dd>
              <RelatedTerms
                environment={environment}
                terms={term.related_by.map((key) => ({ key, name: key, missing: false }))}
              />
            </dd>
          </dl>
        </section>
        <section className="flat-panel">
          <div className="panel-head">
            <h2 className="panel-title">{t("catalog.glossary.term.usedHeading")}</h2>
          </div>
          {term.links.length === 0 ? (
            <p>{t("catalog.glossary.term.noUses")}</p>
          ) : (
            <div
              className="list-scroll"
              role="region"
              aria-label={t("catalog.glossary.term.usedHeading")}
              // A scrolling region must be reachable by keyboard (WCAG 2.1.1).
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
              tabIndex={0}
            >
              <table className="list term-uses">
                <thead>
                  <tr>
                    <th scope="col">{t("catalog.glossary.term.table")}</th>
                    <th scope="col">{t("catalog.glossary.term.what")}</th>
                    <th scope="col">
                      <span className="visually-hidden">{t("catalog.glossary.term.open")}</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {term.links.map((link) => (
                    <UseRow
                      key={`${link.kind}\u0000${link.table}\u0000${link.column ?? ""}`}
                      environment={environment}
                      link={link}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    );
  } else if (resource.error === null) {
    body = <p role="status">{t("session.loading")}</p>;
  } else if (status === 404) {
    body = (
      <div className="empty">
        <p role="alert">
          {t("catalog.glossary.missing", {
            key: markedName(termKey),
            environment: markedName(environment),
          })}
        </p>
        <Link className="button" to={glossaryPath(environment)}>
          {t("catalog.glossary.back")}
        </Link>
      </div>
    );
  } else if (status === 422) {
    body = (
      <p className="step-error" role="alert">
        {resource.error}
      </p>
    );
  } else {
    body = <ReadFailed message={resource.error} onRetry={resource.reload} />;
  }
  return (
    <Page title={term?.name ?? termKey} trail={trail}>
      <p className="term-key">
        <VisibleText text={term?.key ?? termKey} name />
      </p>
      {body}
    </Page>
  );
}
