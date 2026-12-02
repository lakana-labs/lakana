/**
 * Used by: what depends on one column of a table, in a dialog the Columns tab opens from the
 * address. It loads with its own chunk, so the impact list stays out of the table's page.
 *
 * @packageDocumentation
 */
import { type JSX, useRef } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";

import { DialogClose } from "../../shell/DialogClose";
import { markedName } from "../../shell/VisibleText";
import { ImpactList } from "./ImpactList";
import { useTableData } from "./TableContext";
import { useImpact } from "./useImpact";
import "./tableStrings";

/** Properties of {@link UsedByDialog}. */
export interface UsedByDialogProps {
  /** The column's name. */
  readonly column: string;
  /** Closes the dialog: Close, ×, Escape and a press outside it all call it. */
  readonly onClose: () => void;
}

/**
 * The dialog: its title names the column, and under it what surely depends on the column, then
 * what only may use it under "May use this column" with why. It reads when it opens. The title
 * takes the focus when Show more or Try again leaves the list nothing to focus.
 *
 * @param props - The column and the close handler.
 * @param props.column - The column's name.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export default function UsedByDialog({ column, onClose }: UsedByDialogProps): JSX.Element {
  const { t } = useTranslation();
  const { ref, table } = useTableData();
  const read = useImpact(ref.environment, `column:${table.uuid}/${column}`);
  const heading = useRef<HTMLHeadingElement>(null);
  return (
    <ModalOverlay className="palette-overlay" isOpen isDismissable onOpenChange={onClose}>
      <Modal className="float dialog used-by-dialog">
        <Dialog className="palette-dialog dialog-framed">
          <div className="dialog-body">
            <Heading slot="title" level={2} tabIndex={-1} ref={heading}>
              {t("table.columns.usedByTitle", { column: markedName(column) })}
            </Heading>
            <ImpactList
              read={read}
              environment={ref.environment}
              subject="column"
              heading={heading}
            />
            <div className="step-actions">
              <Button className="button" onPress={onClose}>
                {t("table.columns.usedByClose")}
              </Button>
            </div>
          </div>
          <DialogClose onClose={onClose} />
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
