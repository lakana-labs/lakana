/**
 * Settings › Repositories: the repositories one may read, each opening its page, and for those
 * who manage repositories the way to connect one.
 *
 * @packageDocumentation
 */
import { type JSX, type RefObject, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link as RouterLink } from "react-router";
import { Link } from "react-aria-components";

import { listRepositories } from "../api";
import { ViewList } from "../catalog/views/ViewList";
import { CopyLine } from "../shell/CopyLine";
import { useResource } from "../shell/useResource";
import { VisibleText } from "../shell/VisibleText";
import { wordFor } from "../i18n/serverWord";
import { credentialText, lacksCredential } from "./credentialText";
import { mayManageRepositories } from "./places";
import "./repositories.css";
import { repositoryPath } from "./repositoryPaths";
import "./repositoryStrings";
import { SettingsFrame } from "./SettingsFrame";
import "./settingsStrings";
import { useSettingsViewer } from "./viewer";
import { type ListSortSpec, sortRows } from "../shell/listSort";
import { SortHeader } from "../shell/SortHeader";
import { useListSort } from "../shell/useListSort";
import { useWholePages } from "./wholePages";

/** Properties of {@link RepositoryList}. */
interface RepositoryListProps {
  /** Whether the person manages repositories. */
  readonly manages: boolean;
  /** The place's heading, focused after Try again. */
  readonly heading: RefObject<HTMLHeadingElement | null>;
}

/** The columns the repositories sort by, in the browser: the list is read whole. */
const REPOSITORY_SORT: ListSortSpec<"name" | "url" | "kind" | "credential" | "ref"> = {
  fields: { name: "asc", url: "asc", kind: "asc", credential: "asc", ref: "asc" },
  natural: null,
};

/**
 * The repositories in their own scrolling region, or the sentence that there is none.
 *
 * @param props - Whether the person manages repositories, and the heading.
 * @param props.manages - Whether the person manages repositories.
 * @param props.heading - The place's heading.
 * @returns The list.
 */
function RepositoryList({ manages, heading }: RepositoryListProps): JSX.Element {
  const { t } = useTranslation();
  const read = useResource(listRepositories);
  const pages = useWholePages(read, heading);
  const sorting = useListSort(REPOSITORY_SORT);
  const p = "settings.repositoryPages";
  if (read.data?.length === 0) {
    return manages ? (
      <div className="empty">
        <p>{t(`${p}.noneManager`)}</p>
      </div>
    ) : (
      <div className="empty">
        <p>{t(`${p}.noneReader`)}</p>
        <CopyLine text={t(`${p}.listCommand`)} copyLabel={t(`${p}.copyCommand`)} />
      </div>
    );
  }
  const rows = sortRows(read.data ?? [], sorting.sort, {
    name: (repo) => repo.name,
    url: (repo) => repo.url,
    kind: (repo) => wordFor(t, `${p}.kinds.${repo.kind}`, repo.kind),
    credential: (repo) => credentialText(t, repo),
    // The remote's default sorts last.
    ref: (repo) => repo.default_ref,
  });
  return (
    <ViewList
      pages={pages}
      rowCount={rows.length}
      empty=""
      region={t(`${p}.region`)}
      rowsOpen
      scroll="repositories-scroll"
      toolbar={{ count: p }}
      head={
        <tr>
          <SortHeader {...sorting.header("name")}>{t("list.name")}</SortHeader>
          <SortHeader {...sorting.header("url")}>{t(`${p}.url`)}</SortHeader>
          <SortHeader {...sorting.header("kind")}>{t(`${p}.kind`)}</SortHeader>
          <SortHeader {...sorting.header("credential")}>{t(`${p}.credentialHead`)}</SortHeader>
          <SortHeader {...sorting.header("ref")}>{t(`${p}.defaultRef`)}</SortHeader>
          <th scope="col">
            <span className="visually-hidden">{t("list.open")}</span>
          </th>
        </tr>
      }
    >
      {rows.map((repo) => (
        <tr key={repo.id}>
          <td>
            <RouterLink className="row-name" to={repositoryPath(repo.name)}>
              <VisibleText text={repo.name} />
            </RouterLink>
          </td>
          <td className="repository-url">
            <VisibleText text={repo.url} />
          </td>
          <td>{wordFor(t, `${p}.kinds.${repo.kind}`, repo.kind)}</td>
          <td className={lacksCredential(repo) ? "repository-uncredentialed" : undefined}>
            {credentialText(t, repo)}
          </td>
          <td>
            {repo.default_ref === null ? (
              t(`${p}.remoteDefault`)
            ) : (
              <VisibleText text={repo.default_ref} />
            )}
          </td>
          <td>
            <span className="chevron" aria-hidden="true">
              ›
            </span>
          </td>
        </tr>
      ))}
    </ViewList>
  );
}

/**
 * Renders the purpose, the list, and for those who manage repositories the way to Connect a
 * repository.
 *
 * @returns The place.
 */
export function RepositoriesPlace(): JSX.Element {
  const { t } = useTranslation();
  const manages = mayManageRepositories(useSettingsViewer()) === true;
  const heading = useRef<HTMLHeadingElement>(null);
  return (
    <SettingsFrame
      title={t("settings.places.repositories")}
      headingRef={heading}
      action={
        manages && (
          <Link className="button button-primary" href="/settings/repositories/new">
            {t("settings.repositories.connect")}
          </Link>
        )
      }
    >
      <p className="page-purpose">{t("settings.repositories.intro")}</p>
      <RepositoryList manages={manages} heading={heading} />
    </SettingsFrame>
  );
}
