/**
 * A package index's page in Settings › Package indexes: its URL, its credential secret's name,
 * when it was registered and last changed, and, for an index with a secret, whether the secret is
 * set in each environment the person reads.
 *
 * @remarks
 * No answer carries a secret's value: the page shows a name and states only.
 * @packageDocumentation
 */
import {
  type ComponentType,
  type JSX,
  lazy,
  Suspense,
  useCallback,
  useId,
  useRef,
  useState,
} from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router";

import { getPackageIndex, type PackageIndexOut } from "../api";
import { Page } from "../shell/Page";
import { useFocusAfter } from "../shell/useFocusAfter";
import { useResource } from "../shell/useResource";
import { useWhen } from "../shell/useWhen";
import { markedText, VisibleText } from "../shell/VisibleText";
import { DetailRead } from "./DetailRead";
import { PackageIndexCredentials } from "./PackageIndexCredentials";
import type { IndexDialogProps } from "./PackageIndexDialogs";
import "./packageIndexes.css";
import { PACKAGE_INDEXES_PATH } from "./packageIndexPaths";
import "./packageIndexStrings";
import { mayManagePackageIndexes } from "./places";
import "./settingsStrings";
import { useSettingsViewer } from "./viewer";

const P = "settings.packageIndexes";

/** The page's dialogs, each loaded when it is first opened. */
const DIALOGS: Record<"edit" | "remove", ComponentType<IndexDialogProps>> = {
  edit: lazy(async () => ({
    default: (await import("./PackageIndexDialogs")).EditPackageIndexDialog,
  })),
  remove: lazy(async () => ({
    default: (await import("./PackageIndexDialogs")).RemovePackageIndexDialog,
  })),
};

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

/** Properties of {@link OpenDialog}. */
interface OpenDialogProps extends IndexDialogProps {
  /** Which dialog. */
  readonly kind: "edit" | "remove";
}

/**
 * The open dialog.
 *
 * @param props - Which dialog, the index and what to call.
 * @param props.kind - Which dialog.
 * @returns The dialog.
 */
function OpenDialog({ kind, ...props }: OpenDialogProps): JSX.Element {
  const Dialog = DIALOGS[kind];
  return <Dialog {...props} />;
}

/** Properties of {@link PackageIndexPage}. */
export interface PackageIndexPageProps {
  /** The index's name, from the address. */
  readonly name: string;
}

/**
 * Renders the index's page under Settings › Package indexes; an unknown index says so with the
 * way back to the list. For those who manage package indexes, Edit (the page is read again, the
 * focus back on Edit) and Remove (back to the list).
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
  const navigate = useNavigate();
  const manages = mayManagePackageIndexes(useSettingsViewer()) === true;
  // The focus moves once the page is read again, after the dialog has given it back.
  const { target: editButton, arm: armEdit } = useFocusAfter<HTMLButtonElement>(read.data);
  const [open, setOpen] = useState<"edit" | "remove" | null>(null);
  const close = (): void => {
    setOpen(null);
  };
  const done = (kind: "edit" | "remove"): void => {
    setOpen(null);
    if (kind === "remove") {
      void navigate(PACKAGE_INDEXES_PATH, { replace: true });
      return;
    }
    armEdit();
    read.reload();
  };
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
            {manages && (
              <div className="step-actions">
                <Button
                  ref={editButton}
                  className="button"
                  aria-label={t(`${P}.editOf`, { name: markedText(index.name) })}
                  onPress={() => {
                    setOpen("edit");
                  }}
                >
                  {t(`${P}.edit`)}
                </Button>
                <Button
                  className="button"
                  aria-label={t(`${P}.removeOf`, { name: markedText(index.name) })}
                  onPress={() => {
                    setOpen("remove");
                  }}
                >
                  {t(`${P}.remove`)}
                </Button>
              </div>
            )}
            {open !== null && (
              <Suspense fallback={null}>
                <OpenDialog
                  kind={open}
                  index={index}
                  onDone={() => {
                    done(open);
                  }}
                  onClose={close}
                />
              </Suspense>
            )}
          </>
        )}
      </DetailRead>
    </Page>
  );
}
