/**
 * A pointer's history: every move a deploy, rollback or undeploy made, newest first, a page at a
 * time, in a dialog the Overview's Pointers panel opens.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";

import { type ModelRef, pointerHistory } from "../api/models";
import { Unknown, When } from "../catalog/cells";
import { useCursorPages } from "../catalog/views/useCursorPages";
import { ViewList } from "../catalog/views/ViewList";
import { DialogClose } from "../shell/DialogClose";
import { markedText } from "../shell/VisibleText";
import { ChangeWord } from "./words";
import { Commit, HeadRow, Person } from "./frame";
import "./modelStrings";

/** Properties of {@link PointerHistoryDialog}. */
export interface PointerHistoryDialogProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The pointer's name. */
  readonly pointer: string;
  /** Closes the dialog: Close, ×, Escape and a press outside it all call it. */
  readonly onClose: () => void;
}

/**
 * A version a move went from or to, or a dash for none.
 *
 * @param props - The version.
 * @param props.version - The number, or null when the pointer did not stand.
 * @returns The number.
 */
function MovedVersion({ version }: { readonly version: number | null }): JSX.Element {
  const { t } = useTranslation();
  return version === null ? <Unknown words={t("models.history.noVersion")} /> : <>{version}</>;
}

/**
 * The dialog: the pointer's moves (how it changed, from which version to which, when, by which
 * commit and person), Show more while the server has another page, and the words for a pointer
 * whose history holds no move.
 *
 * @param props - The model, the pointer and the close handler.
 * @param props.modelRef - The model.
 * @param props.pointer - The pointer's name.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export function PointerHistoryDialog({
  modelRef: ref,
  pointer,
  onClose,
}: PointerHistoryDialogProps): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(
    (cursor: string | null) => pointerHistory(ref, pointer, cursor),
    [ref, pointer],
  );
  const pages = useCursorPages(pointer, load);
  const moves = pages.items ?? [];
  return (
    <ModalOverlay className="palette-overlay" isOpen isDismissable onOpenChange={onClose}>
      <Modal className="float dialog models-history-dialog">
        <Dialog className="palette-dialog dialog-framed">
          <div className="dialog-body">
            <Heading slot="title" level={2} tabIndex={-1}>
              {t("models.history.title", { pointer: markedText(pointer) })}
            </Heading>
            <ViewList
              pages={pages}
              rowCount={moves.length}
              empty={t("models.history.none")}
              region={t("models.history.region")}
              scroll="models-history-scroll"
              head={
                <HeadRow
                  columns={[
                    { label: t("models.history.change") },
                    { label: t("models.history.from"), number: true },
                    { label: t("models.history.to"), number: true },
                    { label: t("models.history.at") },
                    { label: t("models.history.commit") },
                    { label: t("models.history.by") },
                  ]}
                />
              }
            >
              {moves.map((move) => (
                <tr key={`${move.at}/${String(move.from)}/${String(move.to)}`}>
                  <td>
                    <ChangeWord change={move.change} of="pointer" />
                  </td>
                  <td className="number">
                    <MovedVersion version={move.from} />
                  </td>
                  <td className="number">
                    <MovedVersion version={move.to} />
                  </td>
                  <td className="one-line">
                    <When iso={move.at} never="" />
                  </td>
                  <td>
                    <Commit
                      environment={ref.environment}
                      sha={move.commit_sha}
                      projectVersion={move.project_version_id}
                    />
                  </td>
                  <td>
                    <Person name={move.deployed_by} />
                  </td>
                </tr>
              ))}
            </ViewList>
            <div className="step-actions">
              <Button className="button" onPress={onClose}>
                {t("models.history.close")}
              </Button>
            </div>
          </div>
          <DialogClose onClose={onClose} />
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
