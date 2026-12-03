/**
 * A package index's page in Settings › Package indexes: its URL, its credential secret's name,
 * when it was registered and last changed, and, for an index with a secret, whether the secret is
 * set in each environment the person reads.
 *
 * @remarks
 * No answer carries a secret's value: the page shows a name and states only.
 * @packageDocumentation
 */
import { type JSX, useCallback, useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { getPackageIndex, type PackageIndexOut } from "../api";
import { Page } from "../shell/Page";
import { useResource } from "../shell/useResource";
import { useWhen } from "../shell/useWhen";
import { VisibleText } from "../shell/VisibleText";
import { DetailRead } from "./DetailRead";
import { PackageIndexCredentials } from "./PackageIndexCredentials";
import "./packageIndexes.css";
import { PACKAGE_INDEXES_PATH } from "./packageIndexPaths";
import "./packageIndexStrings";
import "./settingsStrings";

const P = "settings.packageIndexes";

/**
 * The URL, the credential secret's name, and when the index was registered and last changed.
 *
 * @param props - The index.
 * @param props.index - The index.
 * @returns The panel.
 */
function Overview({ index }: { readonly index: PackageIndexOut }): JSX.Element {
  const { t } = useTranslation();
  const when = useWhen();
  const title = useId();
  return (
    <section className="flat-panel settings-panel" aria-labelledby={title}>
      <h2 id={title}>{t(`${P}.overview`)}</h2>
      <dl className="fact-list">
        <dt>{t(`${P}.url`)}</dt>
        <dd className="package-index-url">
          <VisibleText text={index.url} />
        </dd>
        <dt>{t(`${P}.secretHead`)}</dt>
        <dd>
          {index.credential_secret === null ? (
            t(`${P}.noCredential`)
          ) : (
            <VisibleText text={index.credential_secret} />
          )}
        </dd>
        <dt>{t(`${P}.registered`)}</dt>
        <dd>{when(index.created_at)}</dd>
        <dt>{t(`${P}.changed`)}</dt>
        <dd>{when(index.updated_at)}</dd>
      </dl>
    </section>
  );
}

/** Properties of {@link PackageIndexPage}. */
export interface PackageIndexPageProps {
  /** The index's name, from the address. */
  readonly name: string;
}

/**
 * Renders the index's page under Settings › Package indexes; an unknown index says so with the
 * way back to the list.
 *
 * @param props - The index's name.
 * @param props.name - The index's name, from the address.
 * @returns The page.
 */
export function PackageIndexPage({ name }: PackageIndexPageProps): JSX.Element {
  const { t } = useTranslation();
  const heading = useRef<HTMLHeadingElement>(null);
  const load = useCallback(() => getPackageIndex(name), [name]);
  const read = useResource(load);
  return (
    <Page
      title={name}
      headingRef={heading}
      trail={[
        { to: "/settings", label: t("areas.settings.name") },
        { to: PACKAGE_INDEXES_PATH, label: t("settings.places.packageIndexes") },
      ]}
    >
      <DetailRead
        read={read}
        heading={heading}
        missing={<Link to={PACKAGE_INDEXES_PATH}>{t(`${P}.back`)}</Link>}
      >
        {(index) => (
          <>
            <Overview index={index} />
            {index.credential_secret !== null && (
              <PackageIndexCredentials
                index={{ ...index, credential_secret: index.credential_secret }}
              />
            )}
          </>
        )}
      </DetailRead>
    </Page>
  );
}
