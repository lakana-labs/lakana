/**
 * Settings › Package indexes: the private package indexes of the whole instance, each opening
 * its page.
 *
 * @remarks
 * Whoever reads an environment, or manages package indexes, sees the list; the server decides
 * again and a refusal says what it takes. The place's one primary action (Add index, for those
 * who manage package indexes) goes into the frame's `action`.
 * @packageDocumentation
 */
import { type JSX, lazy, type RefObject, Suspense, useRef, useState } from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link as RouterLink } from "react-router";

import { listPackageIndexes } from "../api";
import { ViewList } from "../catalog/views/ViewList";
import { CopyLine } from "../shell/CopyLine";
import { type ListSortSpec, sortRows } from "../shell/listSort";
import { SortHeader } from "../shell/SortHeader";
import { useListSort } from "../shell/useListSort";
import { useResource } from "../shell/useResource";
import { VisibleText } from "../shell/VisibleText";
import "./packageIndexes.css";
import { packageIndexPath } from "./packageIndexPaths";
import "./packageIndexStrings";
import { mayManagePackageIndexes } from "./places";
import { SettingsFrame } from "./SettingsFrame";
import "./settingsStrings";
import { useLeave } from "./useLeave";
import { useSettingsViewer } from "./viewer";
import { useWholePages } from "./wholePages";

const P = "settings.packageIndexes";

// Add index loads when it is first opened.
const AddPackageIndexDialog = lazy(async () => ({
  default: (await import("./PackageIndexDialogs")).AddPackageIndexDialog,
}));

/** The columns the indexes sort by, in the browser: the list is read whole. */
const INDEX_SORT: ListSortSpec<"name" | "url" | "secret"> = {
  fields: { name: "asc", url: "asc", secret: "asc" },
  natural: null,
};

/** Properties of {@link PackageIndexList}. */
interface PackageIndexListProps {
  /** Whether the person manages package indexes. */
  readonly manages: boolean;
  /** The place's heading, focused after Try again. */
  readonly heading: RefObject<HTMLHeadingElement | null>;
}

/**
 * The indexes in their own scrolling region; the sentence that there is none; or why the
 * person may not see them.
 *
 * @param props - Whether the person manages package indexes, and the heading.
 * @param props.manages - Whether the person manages package indexes.
 * @param props.heading - The place's heading.
 * @returns The list.
 */
function PackageIndexList({ manages, heading }: PackageIndexListProps): JSX.Element {
  const { t } = useTranslation();
  const read = useResource(listPackageIndexes);
  const pages = useWholePages(read, heading);
  const sorting = useListSort(INDEX_SORT);
  if (read.failure?.status === 403) {
    return (
      <p className="step-error" role="alert">
        {t(`${P}.refused`)}
      </p>
    );
  }
  if (read.data?.length === 0) {
    return (
      <div className="empty">
        <p>{t(`${P}.none`)}</p>
        {manages && <p>{t(`${P}.noneManager`)}</p>}
        {!manages && <CopyLine text={t(`${P}.listCommand`)} copyLabel={t(`${P}.copyCommand`)} />}
      </div>
    );
  }
  const secret = (index: { readonly credential_secret: string | null }): string =>
    index.credential_secret ?? t(`${P}.noCredential`);
  const rows = sortRows(read.data ?? [], sorting.sort, {
    name: (index) => index.name,
    url: (index) => index.url,
    secret,
  });
  return (
    <ViewList
      pages={pages}
      rowCount={rows.length}
      empty=""
      region={t(`${P}.region`)}
      rowsOpen
      scroll="package-indexes-scroll"
      toolbar={{ count: P }}
      head={
        <tr>
          <SortHeader {...sorting.header("name")}>{t("list.name")}</SortHeader>
          <SortHeader {...sorting.header("url")}>{t(`${P}.url`)}</SortHeader>
          <SortHeader {...sorting.header("secret")}>{t(`${P}.secretHead`)}</SortHeader>
          <th scope="col">
            <span className="visually-hidden">{t("list.open")}</span>
          </th>
        </tr>
      }
    >
      {rows.map((index) => (
        <tr key={index.id}>
          <td>
            <RouterLink className="row-name" to={packageIndexPath(index.name)}>
              <VisibleText text={index.name} />
            </RouterLink>
          </td>
          <td className="package-index-url">
            <VisibleText text={index.url} />
          </td>
          <td>
            {index.credential_secret === null ? (
              t(`${P}.noCredential`)
            ) : (
              <VisibleText text={index.credential_secret} />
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
 * Renders the purpose and the list, and for those who manage package indexes Add index, which
 * goes to the new index's page.
 *
 * @returns The place.
 */
export function PackageIndexesPlace(): JSX.Element {
  const { t } = useTranslation();
  const manages = mayManagePackageIndexes(useSettingsViewer()) === true;
  const heading = useRef<HTMLHeadingElement>(null);
  const [adding, setAdding] = useState(false);
  const closeAdd = (): void => {
    setAdding(false);
  };
  const leave = useLeave(closeAdd);
  return (
    <SettingsFrame
      title={t("settings.places.packageIndexes")}
      headingRef={heading}
      action={
        manages && (
          <Button
            className="button button-primary"
            onPress={() => {
              setAdding(true);
            }}
          >
            {t(`${P}.add`)}
          </Button>
        )
      }
    >
      {adding && (
        <Suspense fallback={null}>
          <AddPackageIndexDialog
            onClose={closeAdd}
            onDone={(index) => {
              leave(packageIndexPath(index.name), {});
            }}
          />
        </Suspense>
      )}
      <p className="page-purpose">{t(`${P}.intro`)}</p>
      <PackageIndexList manages={manages} heading={heading} />
    </SettingsFrame>
  );
}
