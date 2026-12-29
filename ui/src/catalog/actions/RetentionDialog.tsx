/**
 * The dialog that shows when a table expires and changes it: after some days without activity,
 * on a day, or never.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback, useState } from "react";
import {
  Button,
  Heading,
  Input,
  Label,
  NumberField,
  RadioButton,
  RadioField,
  RadioGroup,
  TextField,
} from "react-aria-components";
import { useTranslation } from "react-i18next";
import { getRetention, type RetentionRule, setRetention, type TableRef } from "../../api";
import type { TableRetentionOut } from "../../api";
import { ActionDialog } from "../../shell/ActionDialog";
import { Loaded } from "../../shell/Loaded";
import { useFocusAfter } from "../../shell/useFocusAfter";
import { useResource } from "../../shell/useResource";
import { useWhen } from "../../shell/useWhen";
import { markedText } from "../../shell/VisibleText";
import { useAttempt } from "../../sign-in/Attempt";
import { retentionWords } from "../retention";
import "./actionStrings";
import { ConfirmRow, useConfirm } from "./ConfirmRow";
import { useProtected } from "./useProtected";

/** The three rules a table can have. */
type Choice = "days" | "on" | "never";

/** Every {@link Choice}. */
const CHOICES: readonly Choice[] = ["days", "on", "never"];

/** Properties of {@link RetentionDialog}. */
export interface RetentionDialogProps {
  /** The table. */
  readonly place: TableRef;
  /** Closes the dialog. */
  readonly onClose: () => void;
}

/** What the person chose so far; null for what they left as it was read. */
interface Edits {
  /** The rule. */
  readonly choice: Choice | null;
  /** The days without activity; NaN for an empty field. */
  readonly days: number | null;
  /** The day. */
  readonly day: string | null;
}

/** What the form shows: the edits over the retention as read. */
interface Shown {
  /** The rule. */
  readonly choice: Choice;
  /** The days without activity; NaN for an empty field. */
  readonly days: number;
  /** The day, empty when none is set. */
  readonly day: string;
}

/** Properties of {@link RetentionForm}. */
interface RetentionFormProps {
  /** The table's environment. */
  readonly environment: string;
  /** Whether that environment is protected, so only Never can be chosen. */
  readonly protectedEnvironment: boolean;
  /** The retention as read when the dialog opened. */
  readonly current: TableRetentionOut;
  /** What the fields show. */
  readonly shown: Shown;
  /** Called with what the person changed. */
  readonly onEdit: (edit: Partial<Edits>) => void;
}

/**
 * Writes when the table expires and when it was last used.
 *
 * @param props - The retention.
 * @param props.retention - The retention.
 * @returns The line, or nothing when the table does not expire.
 */
function ExpiryLine({ retention }: { readonly retention: TableRetentionOut }): JSX.Element | null {
  const { t } = useTranslation();
  const when = useWhen();
  if (retention.expires_at === null) {
    return null;
  }
  return (
    <p>
      {t("table.actions.retention.expires", {
        when: when(retention.expires_at),
        last: when(retention.last_activity_at),
      })}
    </p>
  );
}

/**
 * The rule to save.
 *
 * @param shown - What the form shows.
 * @returns The rule, or null while the chosen rule's field is empty.
 */
function ruleOf(shown: Shown): RetentionRule | null {
  const { choice, days, day } = shown;
  if (choice === "days") {
    return Number.isNaN(days) ? null : { days };
  }
  if (choice === "on") {
    return day === "" ? null : { on: day };
  }
  return { never: true };
}

/**
 * The rule a retention as read stands for.
 *
 * @param current - The retention.
 * @returns The rule.
 */
function choiceOf(current: TableRetentionOut): Choice {
  if (current.on !== null && current.days === null) {
    return "on";
  }
  return current.never ? "never" : "days";
}

/**
 * The form on the retention read: the sentence that states it, the three rules and the field of
 * the chosen one.
 *
 * @param props - The retention as read, what the fields show and the edit handler.
 * @param props.environment - The table's environment.
 * @param props.protectedEnvironment - Whether only Never can be chosen.
 * @param props.current - The retention as read when the dialog opened.
 * @param props.shown - What the fields show.
 * @param props.onEdit - Called with what the person changed.
 * @returns The form.
 */
function RetentionForm({
  environment,
  protectedEnvironment,
  current,
  shown,
  onEdit,
}: RetentionFormProps): JSX.Element {
  const { t } = useTranslation();
  const { choice, days, day } = shown;
  return (
    <>
      <p>{retentionWords(t, current)}</p>
      <ExpiryLine retention={current} />
      <RadioGroup
        className="field"
        value={choice}
        onChange={(value) => {
          onEdit({ choice: CHOICES.find((one) => one === value) ?? "never" });
        }}
      >
        <Label>{t("table.actions.retention.rule")}</Label>
        <RadioField value="days" isDisabled={protectedEnvironment}>
          <RadioButton className="radio">{t("table.actions.retention.daysChoice")}</RadioButton>
        </RadioField>
        <RadioField value="on" isDisabled={protectedEnvironment}>
          <RadioButton className="radio">{t("table.actions.retention.onChoice")}</RadioButton>
        </RadioField>
        <RadioField value="never">
          <RadioButton className="radio">{t("table.actions.retention.neverChoice")}</RadioButton>
        </RadioField>
      </RadioGroup>
      {protectedEnvironment && (
        <p>
          {t("table.actions.retention.protectedOnly", {
            environment: markedText(environment),
          })}
        </p>
      )}
      {choice === "days" && (
        <NumberField
          className="field"
          value={days}
          onChange={(value) => {
            onEdit({ days: value });
          }}
          formatOptions={{ useGrouping: false }}
        >
          <Label>{t("table.actions.retention.days")}</Label>
          <Input />
        </NumberField>
      )}
      {choice === "on" && (
        <TextField
          className="field"
          type="date"
          value={day}
          onChange={(value) => {
            onEdit({ day: value });
          }}
        >
          <Label>{t("table.actions.retention.day")}</Label>
          <Input />
        </TextField>
      )}
    </>
  );
}

/**
 * Renders the dialog: it reads the retention, then offers the form; after saving, the new rule's
 * sentence and Close. The server judges the rule. A table a deployed project builds says so in
 * its sentence: its retention has no effect while it is deployed. Cancel is one button from the
 * first moment, so the form's arrival takes neither its focus nor a press on it.
 *
 * @param props - The table and the close handler.
 * @param props.place - The table.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export function RetentionDialog({ place, onClose }: RetentionDialogProps): JSX.Element {
  const { t } = useTranslation();
  const { environment, namespace, name } = place;
  const load = useCallback(
    () => getRetention({ environment, namespace, name }),
    [environment, namespace, name],
  );
  const resource = useResource(load);
  const attempt = useAttempt();
  const known = useProtected(environment);
  const protectedEnvironment = known === true;
  const [edits, setEdits] = useState<Edits>({ choice: null, days: null, day: null });
  const [saved, setSaved] = useState<TableRetentionOut | null>(null);
  const { target: doneLine, arm: armFocus } = useFocusAfter<HTMLParagraphElement>(saved);
  const shownOf = (current: TableRetentionOut): Shown => ({
    // The server refuses days and a day in a protected environment, so only Never remains.
    choice: protectedEnvironment ? "never" : (edits.choice ?? choiceOf(current)),
    days: edits.days ?? current.days ?? Number.NaN,
    day: edits.day ?? current.on?.slice(0, 10) ?? "",
  });
  const rule = resource.data === undefined ? null : ruleOf(shownOf(resource.data));
  const confirm = useConfirm({
    waiting: known === undefined,
    failed: known === null,
    busy: attempt.busy,
    disabled: rule === null,
    onConfirm: () => {
      attempt.run(async () => {
        const answer = await setRetention(place, rule as RetentionRule);
        armFocus();
        setSaved(answer);
      });
    },
  });
  return (
    <ActionDialog onClose={onClose}>
      <Heading slot="title">
        {t("table.actions.retention.title", { table: markedText(`${namespace}.${name}`) })}
      </Heading>
      {saved === null ? (
        <>
          <Loaded resource={resource}>
            {(current) => (
              <RetentionForm
                environment={environment}
                protectedEnvironment={protectedEnvironment}
                current={current}
                shown={shownOf(current)}
                onEdit={(edit) => {
                  setEdits((previous) => ({ ...previous, ...edit }));
                }}
              />
            )}
          </Loaded>
          <ConfirmRow
            attempt={attempt}
            label={t("table.actions.retention.save")}
            confirm={confirm}
            onCancel={onClose}
            ready={resource.data !== undefined}
          />
        </>
      ) : (
        <>
          <p ref={doneLine} tabIndex={-1}>
            {retentionWords(t, saved)}
          </p>
          <ExpiryLine retention={saved} />
          <div className="step-actions">
            <Button className="button button-primary" onPress={onClose}>
              {t("table.actions.retention.close")}
            </Button>
          </div>
        </>
      )}
    </ActionDialog>
  );
}
