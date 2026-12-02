/**
 * How does this join to…: a button on the References tab that opens a dialog, where the person
 * names another table and reads the shortest declared paths from this table to it, step by step.
 * The button, the dialog and its title load with the tab, so the dialog is named from its first
 * frame; what is under the title loads with its own chunk when it first opens.
 *
 * @packageDocumentation
 */
import { type JSX, lazy, Suspense } from "react";
import { Button, Dialog, DialogTrigger, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";

import { DialogClose } from "../../shell/DialogClose";
import { markedName } from "../../shell/VisibleText";
import { useTableData } from "./TableContext";
import "./tableStrings";

/** The dialog's content, loaded when the dialog first opens. */
const JoinPathBody = lazy(() => import("./JoinPathBody"));

/**
 * How does this join to…: the button and its dialog. The dialog asks nothing until a table is
 * named; closing it puts the focus back on the button.
 *
 * @returns The button and its dialog.
 */
export function JoinPathDialog(): JSX.Element {
  const { t } = useTranslation();
  const { ref, table } = useTableData();
  return (
    <DialogTrigger>
      <Button className="button">{t("table.joinPath.open")}</Button>
      <ModalOverlay className="palette-overlay" isDismissable>
        <Modal className="float dialog join-path-dialog">
          <Dialog className="palette-dialog dialog-framed">
            {({ close }) => (
              <>
                <div className="dialog-body">
                  <Heading slot="title" level={2}>
                    {t("table.joinPath.title", { table: markedName(ref.name) })}
                  </Heading>
                  <Suspense fallback={null}>
                    <JoinPathBody table={ref} uuid={table.uuid} close={close} />
                  </Suspense>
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
