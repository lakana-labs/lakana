/**
 * What a search hit says about itself: its title and a quiet second part with its context and
 * the text that matched. The results page and the palette write it the same way.
 *
 * @packageDocumentation
 */
import i18next, { type TFunction } from "i18next";
import type { JSX, ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { SearchHitOut } from "../api/search";
import { relativeTime } from "../catalog/format";
import { languageName } from "../i18n/languageName";
import { markedText, VisibleText } from "../shell/VisibleText";
import { runStatusKind } from "../jobs/status";
import { StatusLabel } from "../status/StatusLabel";
import "./hit.css";
import "./searchStrings";

/** How many characters of a run's id its row shows. */
const SHORT_ID = 8;

/** The fields of a hit whose match needs no words: the title already says it. */
const SAID_BY_TITLE: ReadonlySet<string> = new Set(["name", "id", "job", "repository"]);

/** Properties of {@link HitText}. */
export interface HitTextProps {
  /** The environment searched, which a table's context names. */
  readonly environment: string;
  /** The hit. */
  readonly hit: SearchHitOut;
  /** The present, in milliseconds since the epoch, for a run's age. */
  readonly now: number;
  /** Both parts on one line, as in the palette. */
  readonly compact?: boolean;
  /**
   * Where the title leads: a place makes it the row's link, null a plain name of something with
   * no page; left out, the title is plain text in a row that opens as a whole (an option).
   */
  readonly to?: string | null;
}

/** A hit's title, and the start of a run's id when a job or repository names the run. */
interface Title {
  /** The title. */
  readonly title: string;
  /** The start of the run's id shown beside a named run. */
  readonly id: string | null;
}

/**
 * The title of a hit by kind: a table's dotted name, a column's name, a run's job (else its
 * repository, else the start of its id), a person's name, a term's key. A hit of a
 * kind a newer server adds has its own name. A field its kind needs
 * and the hit lacks falls back to the hit's own name.
 *
 * @param hit - The hit.
 * @returns The title.
 */
function titleOf(hit: SearchHitOut): Title {
  switch (hit.kind) {
    case "table":
      return {
        title:
          hit.namespace === null || hit.table === null ? hit.name : `${hit.namespace}.${hit.table}`,
        id: null,
      };
    case "column":
      return { title: hit.column ?? hit.name, id: null };
    case "run": {
      const short = (hit.run_id ?? hit.name).slice(0, SHORT_ID);
      const named = hit.job ?? hit.repository;
      return { title: named ?? short, id: named === null ? null : short };
    }
    case "principal":
      return { title: hit.principal ?? hit.name, id: null };
    case "term":
      return { title: hit.term ?? hit.name, id: null };
    default:
      return { title: hit.name, id: null };
  }
}

/**
 * The context of a hit: a table's environment, a column's table, a run's state and age, a
 * person's kind, a term's repository.
 *
 * @param hit - The hit.
 * @param environment - The environment searched.
 * @param now - The present.
 * @param t - The translation function.
 * @param language - The interface's language.
 * @returns The context; null for a hit that has none.
 */
function contextOf(
  hit: SearchHitOut,
  environment: string,
  now: number,
  t: TFunction,
  language: string,
): ReactNode {
  switch (hit.kind) {
    case "table":
      return <VisibleText text={environment} name />;
    case "column":
      return hit.namespace === null || hit.table === null ? null : (
        <VisibleText text={`${hit.namespace}.${hit.table}`} name />
      );
    case "run": {
      const age =
        hit.started_at === null
          ? null
          : (relativeTime(hit.started_at, now, language) ?? t("catalog.justNow"));
      return hit.status === null && age === null ? null : (
        <>
          {hit.status !== null && (
            <StatusLabel kind={runStatusKind(hit.status)} value={hit.status} />
          )}
          {hit.status !== null && age !== null && " "}
          {age}
        </>
      );
    }
    case "principal":
      return hit.principal_type === "SERVICE_ACCOUNT" ? t("search.service") : t("search.person");
    case "term":
      return hit.repository === null ? null : <VisibleText text={hit.repository} name />;
    default:
      return null;
  }
}

/**
 * The words that say what matched: the field and the text around the match, and the language of
 * a translated one. A field the interface has no words for shows the text alone.
 *
 * @param hit - The hit.
 * @param t - The translation function.
 * @param language - The interface's language.
 * @returns The sentence; null when the title says it all.
 */
function matchedOf(hit: SearchHitOut, t: TFunction, language: string): string | null {
  if (SAID_BY_TITLE.has(hit.matched) || hit.snippet === null) {
    return null;
  }
  const key = `search.matched.${hit.matched}`;
  const sentence = i18next.exists(key)
    ? t(key, { text: hit.snippet, term: hit.term ?? hit.name })
    : markedText(hit.snippet);
  return hit.translated && hit.language !== null
    ? t("search.translated", { text: sentence, language: languageName(hit.language, language) })
    : sentence;
}

/**
 * Renders a hit: the title, then under it (on the same line when `compact`) its context and what
 * matched, quiet. Server text shows hidden characters as marks.
 *
 * @param props - The environment, the hit, the present and how to lay it out.
 * @param props.environment - The environment searched.
 * @param props.hit - The hit.
 * @param props.now - The present.
 * @param props.compact - Whether both parts share a line.
 * @param props.to - Where the title leads.
 * @returns The title and the second part.
 */
export function HitText({ environment, hit, now, compact = false, to }: HitTextProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const { title, id } = titleOf(hit);
  const context = contextOf(hit, environment, now, t, i18n.language);
  const matched = matchedOf(hit, t, i18n.language);
  const named = <VisibleText text={title} name />;
  const classes = `hit-title${hit.kind === "term" ? " hit-key" : ""}`;
  return (
    <span className={compact ? "hit hit-compact" : "hit"}>
      {typeof to === "string" ? (
        <Link className={`row-name ${classes}`} to={to}>
          {named}
        </Link>
      ) : (
        <span className={to === null ? `row-name ${classes}` : classes}>{named}</span>
      )}
      {id !== null && <span className="hit-id">{id}</span>}
      <span className="second">
        {context}
        {context !== null && matched !== null && " · "}
        {matched}
      </span>
    </span>
  );
}
