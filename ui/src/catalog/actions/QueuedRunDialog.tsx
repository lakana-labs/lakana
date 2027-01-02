/**
 * What the dialogs share that queue work on a table's files: the question with its confirm row,
 * and, once it is queued, the query that does it and the command to follow it.
 *
 * @packageDocumentation
 */
import { type JSX, type ReactNode, useState } from "react";
import { Button, Heading } from "react-aria-components";
import { useTranslation } from "react-i18next";
import type { TableRef } from "../../api";
import { ActionDialog } from "../../shell/ActionDialog";
import { CopyLine } from "../../shell/CopyLine";
import { useFocusAfter } from "../../shell/useFocusAfter";
import { shellQuote } from "../../shell/shellQuote";
import { markedText } from "../../shell/VisibleText";
import { useAttempt } from "../../sign-in/Attempt";
import "./actionStrings";
import { ConfirmRow, useConfirm } from "./ConfirmRow";

/** Properties of {@link QueuedRunDialog}. */
export interface QueuedRunDialogProps {
  /** The table. */
  readonly place: TableRef;
  /** What is done to it, which names the dialog's strings. */
  readonly work: "maintain" | "compact";
  /** Whether what was entered can be sent. */
  readonly complete?: boolean;
  /** Queues the work and answers the query's id. */
  readonly submit: (dryRun: boolean) => Promise<string>;
  /** Closes the dialog. */
  readonly onClose: () => void;
  /** The fields above the dry run. */
  readonly children?: ReactNode;
}

/**
 * Renders the question with a dry run to choose and, after the confirming button, the sentence
 * that names the queued query with a command to follow it: how it runs is shown in the query's
 * own status, not here. A refusal of the server shows as it wrote it and the form stays.
 *
 * @param props - The table, the work and what queues it.
 * @param props.place - The table.
 * @param props.work - What is done to it.
 * @param props.complete - Whether what was entered can be sent.
 * @param props.submit - Queues the work.
 * @param props.onClose - Closes the dialog.
 * @param props.children - The fields above the dry run.
 * @returns The dialog.
 */
export function QueuedRunDialog({
  place,
  work,
  complete = true,
  submit,
  onClose,
  children,
}: QueuedRunDialogProps): JSX.Element {
  const { t } = useTranslation();
  const attempt = useAttempt();
  const [dryRun, setDryRun] = useState(false);
  const [queryId, setQueryId] = useState<string | null>(null);
  const { target: doneLine, arm: armFocus } = useFocusAfter<HTMLParagraphElement>(queryId);
  const queue = (): void => {
    attempt.run(async () => {
      const id = await submit(dryRun);
      armFocus();
      setQueryId(id);
    });
  };
  const confirm = useConfirm({ busy: attempt.busy, disabled: !complete, onConfirm: queue });
  return (
    <ActionDialog onClose={onClose}>
      <Heading slot="title">
        {t(`table.actions.${work}.title`, {
          table: markedText(`${place.namespace}.${place.name}`),
        })}
      </Heading>
      {queryId === null ? (
        <>
          <p>{t(`table.actions.${work}.text`)}</p>
          {children}
          <p>
            <label>
              <input
                type="checkbox"
                checked={dryRun}
                onChange={(event) => {
                  setDryRun(event.target.checked);
                }}
              />{" "}
              {t("table.actions.maintain.dryRun")}
            </label>
          </p>
          <ConfirmRow
            attempt={attempt}
            label={t(`table.actions.${work}.confirm`)}
            confirm={confirm}
            onCancel={onClose}
          />
        </>
      ) : (
        <>
          <p ref={doneLine} tabIndex={-1}>
            {t(`table.actions.${work}.done`, { id: markedText(queryId) })}
          </p>
          <p>{t("table.actions.maintain.follow")}</p>
          <CopyLine
            text={`lakana query status ${shellQuote(queryId)} --env ${shellQuote(place.environment)}`}
            copyLabel={t("table.actions.maintain.copy")}
          />
          <div className="step-actions">
            <Button className="button button-primary" onPress={onClose}>
              {t("table.actions.maintain.close")}
            </Button>
          </div>
        </>
      )}
    </ActionDialog>
  );
}
