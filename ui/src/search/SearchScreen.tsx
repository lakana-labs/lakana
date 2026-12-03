/**
 * The results page, `/search?q=&env=`: what a text finds in one environment, a section per kind.
 *
 * @packageDocumentation
 */
import "./search.css";

import { type JSX, useCallback, useEffect, useRef, useState } from "react";
import { Input, Label, SearchField } from "react-aria-components";
import { useTranslation } from "react-i18next";

import { SEARCH_KINDS, type SearchKindsOut, searchKinds } from "../api/search";
import { ReadFailed } from "../catalog/ReadFailed";
import { EnvironmentPicker } from "../shell/EnvironmentPicker";
import { Page } from "../shell/Page";
import { settingParam, useAddressParams } from "../shell/useAddressParams";
import { useRecordedRead } from "../shell/useRecordedRead";
import { markedName } from "../shell/VisibleText";
import { MIN_SEARCH } from "./searchPath";
import { SearchSection } from "./SearchSection";
import { rememberSearchEnvironment, useSearchEnvironment } from "./useSearchEnvironment";
import "./searchStrings";

// How long typing must pause before the address, and so the search, follows; as in People.
const SEARCH_PAUSE_MS = 250;

// The longest text the field takes; the server refuses more.
const Q_MAX = 200;

/** How many hits of each kind the page shows before Show all. */
const PER_KIND = 5;

/** Properties of {@link SearchBox}. */
interface SearchBoxProps {
  /** The text the address holds. */
  readonly q: string;
  /** Called with the text once typing pauses, and at once on Enter. */
  readonly onSearch: (q: string) => void;
}

/**
 * The search field. The text is the field's own while typing; once typing pauses (or on Enter)
 * it is handed on, and when the address holds other text (Back, a link) the field follows.
 *
 * @param props - The address's text and the handler.
 * @param props.q - The address's text.
 * @param props.onSearch - Called with the text.
 * @returns The field.
 */
function SearchBox({ q, onSearch }: SearchBoxProps): JSX.Element {
  const { t } = useTranslation();
  const [words, setWords] = useState(q);
  // What the field last handed on, so the address catching up with a keystroke never puts older
  // text back.
  const sent = useRef(q);
  useEffect(() => {
    if (q !== sent.current) {
      sent.current = q;
      setWords(q);
    }
  }, [q]);
  useEffect(() => {
    const wanted = words.trim();
    if (wanted === sent.current) {
      return undefined;
    }
    const timer = setTimeout(() => {
      // Enter may have handed the same text on already.
      if (wanted !== sent.current) {
        sent.current = wanted;
        onSearch(wanted);
      }
    }, SEARCH_PAUSE_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [words, onSearch]);
  return (
    <SearchField
      className="field search-field"
      value={words}
      onChange={setWords}
      onSubmit={(value) => {
        const wanted = value.trim();
        if (wanted !== sent.current) {
          sent.current = wanted;
          onSearch(wanted);
        }
      }}
    >
      <Label className="visually-hidden">{t("search.field")}</Label>
      <Input placeholder={t("search.field")} maxLength={Q_MAX} />
    </SearchField>
  );
}

/** Properties of {@link Results}. */
interface ResultsProps {
  /** The environment searched. */
  readonly environment: string;
  /** The text searched, at least {@link MIN_SEARCH} characters. */
  readonly q: string;
}

/**
 * Reads and shows the answer for one environment and text. A new text reads again, aborting the
 * request of the old one; a change of the interface language and StrictMode read nothing again.
 *
 * @param props - The environment and the text.
 * @param props.environment - The environment.
 * @param props.q - The text.
 * @returns The state, or the sections.
 */
function Results({ environment, q }: ResultsProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const older = useRef<AbortController | null>(null);
  const read = useCallback(() => {
    older.current?.abort();
    const controller = new AbortController();
    older.current = controller;
    rememberSearchEnvironment(environment);
    return searchKinds(environment, q, PER_KIND, controller.signal);
  }, [environment, q]);
  const answer = useRecordedRead(read);
  const named = markedName(environment);
  if (answer.busy) {
    return (
      <p className="step-status" role="status">
        {t("search.searching", { environment: named })}
      </p>
    );
  }
  // A refusal of the server (a text it refuses, an environment the person may not read) is
  // told in its words, with no Try again.
  if (answer.failure?.status === 422 || answer.failure?.status === 403) {
    return (
      <p className="step-error" role="alert">
        {answer.error}
      </p>
    );
  }
  if (answer.failure?.status === 404) {
    return <p className="empty">{t("search.gone", { environment: named })}</p>;
  }
  if (answer.error !== null) {
    return <ReadFailed message={answer.error} onRetry={answer.reload} />;
  }
  // Not busy and not failed: the read has answered.
  const { kinds: answered } = answer.data as SearchKindsOut;
  // The server's order is the page's order, and a kind it did not search is never shown.
  const searched = SEARCH_KINDS.flatMap((kind) =>
    answered.filter((group) => group.kind === kind && group.searched),
  );
  const found = searched.filter((group) => group.count > 0);
  const empty = searched.filter((group) => group.count === 0);
  const language = i18n.language;
  if (searched.length === 0) {
    return <p className="empty">{t("search.nothingToSearch", { environment: named })}</p>;
  }
  if (found.length === 0) {
    const kinds = new Intl.ListFormat(language, { type: "disjunction" }).format(
      searched.map((group) => t(`search.kindOne.${group.kind}`)),
    );
    return <p className="empty">{t("search.nothing", { kinds, q, environment: named })}</p>;
  }
  return (
    <>
      <div className="panel-stack">
        {found.map((group) => (
          <SearchSection
            key={`${environment}\u0000${q}\u0000${group.kind}`}
            environment={environment}
            q={q}
            group={group}
            reload={answer.reload}
          />
        ))}
      </div>
      {empty.length > 0 && (
        <p className="second search-none">
          {t("search.noneOf", {
            kinds: new Intl.ListFormat(language, { type: "unit" }).format(
              empty.map((group) =>
                t("search.heading", { kind: t(`search.kinds.${group.kind}`), count: 0 }),
              ),
            ),
          })}
        </p>
      )}
    </>
  );
}

/**
 * The results page: a search field and the environment picker, then what the text finds in that
 * environment, a section per kind. The text and the environment are the address's; typing
 * replaces the text there after a pause, so Back leaves the page, and a choice in the picker
 * pushes the environment and is remembered for the next search.
 *
 * @returns The page.
 */
export function SearchScreen(): JSX.Element {
  const { t } = useTranslation();
  const [params, update] = useAddressParams();
  const q = params.get("q") ?? "";
  const asked = params.get("env") ?? "";
  const { environment, environments, failed, reload } = useSearchEnvironment(
    asked === "" ? null : asked,
  );
  const onSearch = useCallback(
    (text: string) => {
      update(settingParam("q", text), { replace: true });
    },
    [update],
  );
  const text = q.trim();
  const named = environment === null ? "" : markedName(environment);
  let body: JSX.Element | null;
  if (environment === null) {
    if (environments !== null) {
      body = <p className="empty">{t("search.noEnvironment")}</p>;
    } else if (failed !== null) {
      body = <ReadFailed message={failed} onRetry={reload} />;
    } else {
      body = (
        <p className="step-status" role="status">
          {t("search.loadingEnvironments")}
        </p>
      );
    }
  } else if (text.length < MIN_SEARCH) {
    body = <p className="empty">{t("search.tooShort", { environment: named })}</p>;
  } else {
    body = <Results environment={environment} q={text} />;
  }
  return (
    <Page title={t("search.title")}>
      <div className="toolbar">
        <SearchBox q={q} onSearch={onSearch} />
        {environments !== null && environments.length > 0 && (
          <div className="toolbar-end">
            <EnvironmentPicker
              environments={environments}
              value={environment}
              onChange={(chosen) => {
                rememberSearchEnvironment(chosen);
                update(settingParam("env", chosen));
              }}
            />
          </div>
        )}
      </div>
      <div className="search-results">{body}</div>
    </Page>
  );
}
