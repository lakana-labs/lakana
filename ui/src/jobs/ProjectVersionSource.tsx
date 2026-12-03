/**
 * The SQL of one asset or check of a project version, in a dialog the address opens
 * (`?asset=<table>`, `?check=<name>`). It loads with its own chunk, and reads the source only
 * when it opens: the server records each read in the audit log.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback, useRef } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { getVersionSource } from "../api/projectVersions";
import { ReadFailed } from "../catalog/ReadFailed";
import { splitDotted, tablePath } from "../catalog/paths";
import { DialogClose } from "../shell/DialogClose";
import { SourceText } from "../shell/SourceText";
import { useResource } from "../shell/useResource";
import { VisibleText } from "../shell/VisibleText";
import { Fact } from "./Fact";
import "./projectVersionStrings";
import { ownWords, sqlShown, SqlWords, type VersionEntry } from "./versionSql";

/** The statuses that are the server's refusal, said in its sentence without Try again. */
const REFUSALS: readonly number[] = [403, 404, 422];

/** Properties of {@link ProjectVersionSource}. */
export interface ProjectVersionSourceProps {
  /** The version's environment. */
  readonly environment: string;
  /** The version's id. */
  readonly id: string;
  /** The version's commit, whole. */
  readonly commit: string;
  /** Whether the address names an asset or a check. */
  readonly kind: "asset" | "check";
  /** The asset's table or the check's name, as the address names it. */
  readonly name: string;
  /** Closes the dialog: Close, ×, Escape and a press outside it all call it. */
  readonly onClose: () => void;
}

/**
 * Reads the entry's source once per open. The read is kept while it is on its way, so that
 * StrictMode's second mount of the effect waits for the same answer instead of asking (and
 * recording) again; Try again, after it settled, reads anew.
 *
 * @param environment - The version's environment.
 * @param id - The version's id.
 * @param kind - Asset or check.
 * @param name - The table or the name.
 * @returns The read.
 */
function useSourceRead(environment: string, id: string, kind: "asset" | "check", name: string) {
  const reading = useRef<Promise<VersionEntry> | null>(null);
  const load = useCallback((): Promise<VersionEntry> => {
    if (reading.current === null) {
      const read = getVersionSource(environment, id, { kind, name }).finally(() => {
        reading.current = null;
      });
      reading.current = read;
    }
    return reading.current;
  }, [environment, id, kind, name]);
  return useResource(load);
}

/** Properties of {@link SourceBody}. */
interface SourceBodyProps {
  /** The entry, as the server answered it. */
  readonly entry: VersionEntry;
  /** The version's commit, whole. */
  readonly commit: string;
}

/**
 * Where the source is (its path and the commit), then its text, with the server's note above it
 * when values that look like credentials are shown as `••••`; or, for an entry withheld by now,
 * why, and what to do in the server's words.
 *
 * @param props - The entry and the commit.
 * @param props.entry - The entry.
 * @param props.commit - The commit.
 * @returns The body.
 */
function SourceBody({ entry, commit }: SourceBodyProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <>
      <dl className="jobs-facts-list">
        <Fact term={t("jobs.version.source.path")}>
          <VisibleText text={entry.path ?? ""} />
        </Fact>
        <Fact term={t("jobs.version.source.commit")}>
          <code className="jobs-commit">
            <VisibleText text={commit} />
          </code>
        </Fact>
      </dl>
      {sqlShown(entry) ? (
        <>
          {entry.hidden_credentials > 0 && entry.credential_message !== null && (
            <p className="step-warning">
              <VisibleText text={entry.credential_message} />
            </p>
          )}
          <SourceText content={entry.sql ?? ""} label={t("jobs.version.sourceText")} />
        </>
      ) : (
        <>
          <p>
            <SqlWords entry={entry} />
          </p>
          {ownWords(entry) && entry.content_message !== null && (
            <p>
              <VisibleText text={entry.content_message} />
            </p>
          )}
        </>
      )}
    </>
  );
}

/**
 * The dialog: its title names the asset or check; under it the source as read, why it is not
 * shown, the server's refusal (an entry the version does not have), or, when the server could not
 * record the view in the audit log, that the SQL is not shown, with Try again. An asset links to
 * its table.
 *
 * @param props - The version, the entry and the close.
 * @param props.environment - The version's environment.
 * @param props.id - The version's id.
 * @param props.commit - The version's commit.
 * @param props.kind - Asset or check.
 * @param props.name - The table or the name.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export default function ProjectVersionSource({
  environment,
  id,
  commit,
  kind,
  name,
  onClose,
}: ProjectVersionSourceProps): JSX.Element {
  const { t } = useTranslation();
  const source = useSourceRead(environment, id, kind, name);
  const table = kind === "asset" ? splitDotted(name) : null;
  let body: JSX.Element;
  if (source.error !== null) {
    const status = source.failure?.status ?? 0;
    body = REFUSALS.includes(status) ? (
      <p role="alert">{source.error}</p>
    ) : (
      <ReadFailed
        message={status === 503 ? t("jobs.version.auditUnavailable") : source.error}
        onRetry={source.reload}
      />
    );
  } else if (source.data === undefined) {
    body = <p role="status">{t("jobs.version.source.reading")}</p>;
  } else {
    body = <SourceBody entry={source.data} commit={commit} />;
  }
  return (
    <ModalOverlay className="palette-overlay" isOpen isDismissable onOpenChange={onClose}>
      <Modal className="float dialog jobs-source-dialog">
        <Dialog className="palette-dialog dialog-framed">
          <div className="dialog-body">
            <Heading slot="title" level={2}>
              {t("jobs.version.source.title", { name })}
            </Heading>
            {body}
            {table !== null && source.data !== undefined && (
              <p>
                <Link to={tablePath(environment, table.namespace, table.name)}>
                  {t("jobs.version.source.openTable")}
                  <span aria-hidden="true"> ›</span>
                </Link>
              </p>
            )}
            <div className="step-actions">
              <Button className="button" onPress={onClose}>
                {t("jobs.version.source.close")}
              </Button>
            </div>
          </div>
          <DialogClose onClose={onClose} />
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
