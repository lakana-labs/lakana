/**
 * A column's full drift profile, in a dialog the Health tab opens from a drift signal's row
 * (`?profile=<column>`, #1052): the profile of the snapshot the signal judged, its reference
 * profile beside it, and the table's profiled snapshots, any of which shows its own. It loads
 * with its own chunk, so the profiles stay out of the Health tab's.
 *
 * @remarks
 * A snapshot's id is a 64-bit integer. The health's JSON holds it as a rounded number, so the
 * dialog finds the signal's snapshot and its reference in the list (which keeps every digit) by
 * comparing their numbers, and reads a profile by the listed id only.
 * @packageDocumentation
 */
import { type JSX, useCallback, useState } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";

import type { TableRef } from "../../api";
import { getTableProfile, listTableProfiles, type TableProfileOut } from "../../api/profiles";
import { DialogClose } from "../../shell/DialogClose";
import { ListHead } from "../../shell/ListHead";
import { PendingButton } from "../../shell/PendingButton";
import { markedName } from "../../shell/VisibleText";
import { useLaterPages } from "../../shell/useLaterPages";
import { useResource } from "../../shell/useResource";
import { useWhen } from "../../shell/useWhen";
import { problemText } from "../../sign-in/messages";
import { When } from "../cells";
import { ReadFailed } from "../ReadFailed";
import { ColumnProfileView } from "./ColumnProfileView";
import "./profileStrings";

/** The strings of the dialog. */
const D = "columnProfile.dialog";

/** Properties of {@link ProfileDialog}. */
export interface ProfileDialogProps {
  /**
   * The table whose Health tab opened it. A prop, not the page's context, so that the dialog's
   * chunk does not import the table page's.
   */
  readonly table: TableRef;
  /** The column whose profile it shows. */
  readonly column: string;
  /** The snapshot the drift signal judged, as the health's JSON read it; null when none. */
  readonly snapshot: number | null;
  /** The snapshot whose profile the signal judged it against, as read; null when none. */
  readonly reference: number | null;
  /** Closes the dialog: Close, ×, Escape and a press outside it all call it. */
  readonly onClose: () => void;
}

/** Properties of {@link SnapshotProfile}. */
interface SnapshotProfileProps {
  /** The table. */
  readonly table: TableRef;
  /** The column. */
  readonly column: string;
  /** The snapshot, with every digit. */
  readonly id: string;
  /** The section's heading. */
  readonly heading: string;
}

/**
 * One snapshot's profile of the column under its heading: when it was done and the column's
 * profile. It says while it reads, when the retention removed it (404), when the profile holds
 * no such column, and why any other read failed, with Try again.
 *
 * @param props - The table, the column, the snapshot and the heading.
 * @param props.table - The table.
 * @param props.column - The column.
 * @param props.id - The snapshot.
 * @param props.heading - The section's heading.
 * @returns The section.
 */
function SnapshotProfile({ table, column, id, heading }: SnapshotProfileProps): JSX.Element {
  const { t } = useTranslation();
  const when = useWhen();
  const { environment, namespace, name } = table;
  const load = useCallback(
    () => getTableProfile({ environment, namespace, name }, id),
    [environment, namespace, name, id],
  );
  const read = useResource(load);
  let body: JSX.Element;
  if (read.data !== undefined) {
    const profile = read.data;
    const found = profile.columns?.find((each) => each.name === column);
    body = (
      <>
        <p className="second">{t(`${D}.profiledAt`, { when: when(profile.profiled_at) })}</p>
        {found === undefined ? (
          <p>{t(`${D}.noColumn`, { column: markedName(column) })}</p>
        ) : (
          <ColumnProfileView column={found} sampled={profile.sampled} />
        )}
      </>
    );
  } else if (read.failure?.status === 404) {
    body = <p>{t(`${D}.gone`)}</p>;
  } else if (read.busy || read.error === null) {
    body = <p role="status">{t(`${D}.readingProfile`)}</p>;
  } else {
    body = <ReadFailed message={read.error} onRetry={read.reload} />;
  }
  return (
    <section className="profile-snapshot">
      <h3 className="block-subheading">{heading}</h3>
      {body}
    </section>
  );
}

/** Properties of {@link SnapshotRow}. */
interface SnapshotRowProps {
  /** The listed profile. */
  readonly profile: TableProfileOut;
  /** Whether it is the one shown. */
  readonly shown: boolean;
  /** Whether it is the reference profile. */
  readonly reference: boolean;
  /** Shows it. */
  readonly onPick: (id: string) => void;
}

/**
 * One profiled snapshot: its id, which shows its profile, when it was done, its rows, and
 * whether it is the one shown or the reference. A profile without a snapshot cannot be read.
 *
 * @param props - The profile and what it is.
 * @param props.profile - The listed profile.
 * @param props.shown - Whether it is the one shown.
 * @param props.reference - Whether it is the reference profile.
 * @param props.onPick - Shows it.
 * @returns The row.
 */
function SnapshotRow({ profile, shown, reference, onPick }: SnapshotRowProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const id = profile.snapshot_id;
  return (
    <tr>
      <td>
        {id === null ? (
          t(`${D}.noSnapshot`)
        ) : (
          <button
            type="button"
            className="link-button"
            aria-current={shown ? "true" : undefined}
            onClick={() => {
              onPick(id);
            }}
          >
            {id}
          </button>
        )}
      </td>
      <td className="one-line">
        <When iso={profile.profiled_at} never="" />
      </td>
      <td className="number">
        {profile.rows === null
          ? t(`${D}.unreadable`)
          : new Intl.NumberFormat(i18n.language).format(profile.rows)}
      </td>
      <td>
        {shown && <span className="pill pill-neutral">{t(`${D}.shown`)}</span>}
        {!shown && reference && (
          <span className="pill pill-neutral">{t(`${D}.referenceMark`)}</span>
        )}
      </td>
    </tr>
  );
}

/**
 * The listed snapshot whose number is the one the health read.
 *
 * @param listed - The listed profiles.
 * @param read - The snapshot as the health's JSON read it; null for none.
 * @returns Its id with every digit, or null when none is listed.
 */
function listedId(listed: readonly TableProfileOut[], read: number | null): string | null {
  return (
    listed.find((profile) => profile.snapshot_id !== null && Number(profile.snapshot_id) === read)
      ?.snapshot_id ?? null
  );
}

/**
 * The dialog: its title names the column. Under it the profile of the snapshot the signal judged,
 * else of the newest listed snapshot, beside its reference while that one is shown; then every
 * profiled snapshot, newest first, a page at a time, each showing its profile when picked, the
 * one shown and the reference marked. It says while the list reads, when the table has no
 * profile, and why a read failed, with Try again.
 *
 * @param props - The table, the column, the signal's snapshots and the close handler.
 * @param props.table - The table whose Health tab opened it.
 * @param props.column - The column.
 * @param props.snapshot - The snapshot the signal judged.
 * @param props.reference - The snapshot it was judged against.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export default function ProfileDialog({
  table,
  column,
  snapshot,
  reference,
  onClose,
}: ProfileDialogProps): JSX.Element {
  const { t } = useTranslation();
  const { environment, namespace, name } = table;
  const [picked, setPicked] = useState<string | null>(null);
  const readPage = useCallback(
    (cursor: string | null) => listTableProfiles({ environment, namespace, name }, cursor),
    [environment, namespace, name],
  );
  const load = useCallback(() => readPage(null), [readPage]);
  const first = useResource(load);
  const { pages, cursor, loadingMore, laterError, holder, heading, more, retry, retryMore } =
    useLaterPages(first, readPage, "tbody button");
  const listed = pages.flatMap((page) => page.items);
  const judged =
    listedId(listed, snapshot) ??
    listed.find((profile) => profile.snapshot_id !== null)?.snapshot_id ??
    null;
  const shown = picked ?? judged;
  const referenceId = listedId(listed, reference);
  const isReference = (profile: TableProfileOut): boolean =>
    profile.reference || (profile.snapshot_id !== null && profile.snapshot_id === referenceId);
  let body: JSX.Element;
  if (first.data === undefined) {
    body =
      first.busy || first.error === null ? (
        <p role="status">{t(`${D}.reading`)}</p>
      ) : (
        <ReadFailed message={first.error} onRetry={retry} />
      );
  } else if (listed.length === 0) {
    body = <p>{t(`${D}.none`)}</p>;
  } else {
    body = (
      <>
        <div className="profile-pair">
          {shown !== null && (
            <SnapshotProfile
              key={`shown ${shown}`}
              table={table}
              column={column}
              id={shown}
              heading={t(`${D}.snapshot`, { id: shown })}
            />
          )}
          {shown === judged && referenceId !== null && referenceId !== shown && (
            <SnapshotProfile
              key={`reference ${referenceId}`}
              table={table}
              column={column}
              id={referenceId}
              heading={t(`${D}.reference`, { id: referenceId })}
            />
          )}
        </div>
        <section className="profile-snapshots" ref={holder}>
          <h3 className="block-subheading">{t(`${D}.snapshots`)}</h3>
          <div
            className="list-scroll"
            role="region"
            aria-label={t(`${D}.snapshotsRegion`)}
            // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            tabIndex={0}
          >
            <table className="list list-static">
              <ListHead
                columns={[t(`${D}.snapshotHead`), t(`${D}.profiledHead`), t(`${D}.rowsHead`)]}
                hidden={[t(`${D}.markHead`)]}
              />
              <tbody>
                {listed.map((profile, index) => (
                  <SnapshotRow
                    key={`${profile.snapshot_id ?? "none"} ${String(index)}`}
                    profile={profile}
                    shown={profile.snapshot_id !== null && profile.snapshot_id === shown}
                    reference={isReference(profile)}
                    onPick={setPicked}
                  />
                ))}
              </tbody>
            </table>
          </div>
          {laterError === null ? (
            cursor !== null && (
              <div className="button-row">
                <PendingButton className="button" pending={loadingMore} onPress={more}>
                  {t(`${D}.showMore`)}
                </PendingButton>
              </div>
            )
          ) : (
            <ReadFailed message={problemText(t, laterError)} onRetry={retryMore} />
          )}
        </section>
      </>
    );
  }
  return (
    <ModalOverlay className="palette-overlay" isOpen isDismissable onOpenChange={onClose}>
      <Modal className="float dialog profile-dialog">
        <Dialog className="palette-dialog dialog-framed">
          <div className="dialog-body">
            <Heading slot="title" level={2} tabIndex={-1} ref={heading}>
              {t(`${D}.title`, { column: markedName(column) })}
            </Heading>
            {body}
            <div className="step-actions">
              <Button className="button" onPress={onClose}>
                {t(`${D}.close`)}
              </Button>
            </div>
          </div>
          <DialogClose onClose={onClose} />
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
