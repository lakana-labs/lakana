/**
 * Show source: a button that opens the file that defines a table in a dialog, with where the
 * file is, the defining line marked and the server's link to the git host. The file is read only
 * when the dialog opens; closing it puts the focus back on the button. Defined in on the table's
 * page and a failed task's controls both use it.
 *
 * @packageDocumentation
 */
import { type JSX, type ReactNode, useCallback } from "react";
import { Button, Dialog, DialogTrigger, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";

import {
  getDefinitionFile,
  type TableDefinitionFileOut,
  type TableDefinitionOut,
  type TableRef,
} from "../../api";
import { DialogClose } from "../../shell/DialogClose";
import { SourceText } from "../../shell/SourceText";
import { useRecordedRead } from "../../shell/useRecordedRead";
import { markedText, VisibleText } from "../../shell/VisibleText";
import { serverBusy } from "../../sign-in/messages";
import "./tableStrings";
import { ReadFailed } from "../ReadFailed";

/** A definition the server found: every field of the location is set. */
interface Location {
  /** The repository's name. */
  readonly repository: string;
  /** The file's path in the repository. */
  readonly path: string;
  /** The deployed commit. */
  readonly commit: string;
  /** The line the file defines the table on. */
  readonly line: number;
  /** The server's link to the line, when it is an HTTPS link. */
  readonly link: string | null;
}

/**
 * The location of an answer, or null for a table no deployment defines. The link is the
 * server's, never built here, and kept only when it is an HTTPS address.
 *
 * @param answer - The server's answer.
 * @returns The location, or null.
 */
export function locationOf(answer: TableDefinitionOut): Location | null {
  const { defined, repository, path, commit, line, browse_url: browse } = answer;
  if (!defined || repository === null || path === null || commit === null || line === null) {
    return null;
  }
  return { repository, path, commit, line, link: httpsLink(browse) };
}

/**
 * A link of the server's, kept only when it is an HTTPS address.
 *
 * @param url - The server's link, or null.
 * @returns The link, or null when there is none or it is not an HTTPS address.
 */
function httpsLink(url: string | null): string | null {
  return url !== null && url.startsWith("https://") && URL.canParse(url) ? url : null;
}

/** Properties of {@link HostLink}. */
export interface HostLinkProps {
  /** The server's link, or null. */
  readonly url: string | null;
  /** What the link says, before its arrow. */
  readonly label: string;
  /** Text before the link, drawn only when the link is. */
  readonly before?: string | undefined;
}

/**
 * The server's link to the file on the git host, opened in a new tab without an opener or a
 * referrer. Nothing is drawn unless the link is an HTTPS address.
 *
 * @param props - The link.
 * @param props.url - The server's link, or null.
 * @param props.label - What the link says.
 * @param props.before - Text drawn before the link.
 * @returns The link, or nothing.
 */
export function HostLink({ url, label, before }: HostLinkProps): JSX.Element | null {
  const { t } = useTranslation();
  const href = httpsLink(url);
  if (href === null) {
    return null;
  }
  return (
    <>
      {before}
      <a href={href} target="_blank" rel="noopener noreferrer">
        {label}
        <span aria-hidden="true"> ↗</span>
        <span className="visually-hidden"> {t("home.newTab")}</span>
      </a>
    </>
  );
}

/** Properties of {@link FileBody}. */
interface FileBodyProps {
  /** The table. */
  readonly place: TableRef;
}

/**
 * Reads the file when it mounts, that is when the dialog opens, once for the whole open (the
 * server records each read; Try again reads anew), and shows the text, the server's
 * sentence for why it is not shown, or why it could not be read with Try again. Above a text whose
 * values that look like credentials the server shows as `••••`, its sentence says so. A 503 means the
 * read could not be recorded in the audit log, so no text came, unless the server was busy.
 *
 * @param props - The table.
 * @param props.place - The table.
 * @returns The file's place, and its text or why not.
 */
function FileBody({ place }: FileBodyProps): JSX.Element {
  const { t } = useTranslation();
  const { environment, namespace, name } = place;
  // Keyed on the table's fields, not the object: a caller that builds `place` on every render
  // (a task's controls) must not make each render a new read, which the server would record.
  const load = useCallback(
    () => getDefinitionFile({ environment, namespace, name }),
    [environment, namespace, name],
  );
  const file = useRecordedRead<TableDefinitionFileOut>(load);
  if (file.error !== null) {
    const message =
      file.failure?.status === 503 && !serverBusy(file.failure)
        ? t("table.definedIn.auditUnavailable")
        : file.error;
    return <ReadFailed message={message} onRetry={file.reload} />;
  }
  if (file.data === undefined) {
    return <p role="status">{t("table.definedIn.reading")}</p>;
  }
  const where = locationOf(file.data);
  if (where === null) {
    // A deploy between the two reads can leave the table defined by no project.
    return <p>{t("table.definedIn.gone")}</p>;
  }
  return (
    <>
      <dl className="source-where">
        <div className="fact">
          <dt>{t("table.definedIn.repository")}</dt>
          <dd>
            <VisibleText text={where.repository} />
          </dd>
        </div>
        <div className="fact">
          <dt>{t("table.definedIn.path")}</dt>
          <dd>
            <VisibleText text={where.path} />
          </dd>
        </div>
        <div className="fact">
          <dt>{t("table.definedIn.commit")}</dt>
          <dd>
            <VisibleText text={where.commit} />
          </dd>
        </div>
      </dl>
      {file.data.content === null ? (
        <p>
          <VisibleText text={file.data.message ?? ""} />
        </p>
      ) : (
        <>
          {typeof file.data.hidden_message === "string" && (
            <p className="step-warning">
              <VisibleText text={file.data.hidden_message} />
            </p>
          )}
          <SourceText
            content={file.data.content}
            label={t("table.definedIn.text")}
            line={where.line}
          />
        </>
      )}
      {where.link !== null && (
        <p>
          <HostLink url={where.link} label={t("table.definedIn.openHost")} />
        </p>
      )}
    </>
  );
}

/** Properties of {@link SourceButton}. */
export interface SourceButtonProps {
  /** The table whose defining file the dialog shows. */
  readonly place: TableRef;
  /** What the button says. */
  readonly label: ReactNode;
  /**
   * The button's class: `link-button` (a link in a sentence, as Defined in shows it) by default,
   * `button` beside other buttons, as a task's controls show it.
   */
  readonly className?: "link-button" | "button";
}

/**
 * The button that opens the table's defining file in a dialog. The file is read only when the
 * dialog opens, and closing the dialog puts the focus back on the button.
 *
 * @param props - The table and the button's label.
 * @param props.place - The table.
 * @param props.label - What the button says.
 * @param props.className - The button's class.
 * @returns The button and its dialog.
 */
export function SourceButton({
  place,
  label,
  className = "link-button",
}: SourceButtonProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <DialogTrigger>
      <Button className={className}>{label}</Button>
      <ModalOverlay className="palette-overlay" isDismissable>
        <Modal className="float dialog source-dialog">
          <Dialog className="palette-dialog dialog-framed">
            {({ close }) => (
              <>
                <div className="dialog-body">
                  <Heading slot="title" level={2}>
                    {t("table.definedIn.title", { name: markedText(place.name) })}
                  </Heading>
                  <FileBody place={place} />
                  <div className="step-actions">
                    <Button className="button" onPress={close}>
                      {t("table.definedIn.close")}
                    </Button>
                  </div>
                </div>
                <DialogClose onClose={close} />
              </>
            )}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </DialogTrigger>
  );
}
