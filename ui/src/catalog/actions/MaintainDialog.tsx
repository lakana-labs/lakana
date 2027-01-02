/**
 * The form that queues maintenance for a table.
 *
 * @packageDocumentation
 */
import { type JSX, useState } from "react";
import { Input, Label, NumberField } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { MAINTENANCE_DEFAULTS, maintainTable, type TableRef } from "../../api";
import "./actionStrings";
import { QueuedRunDialog } from "./QueuedRunDialog";

/** Properties of {@link MaintainDialog}. */
export interface MaintainDialogProps {
  /** The table. */
  readonly place: TableRef;
  /** Closes the dialog. */
  readonly onClose: () => void;
}

/** Properties of the number fields of the form. */
interface CountFieldProps {
  /** The label. */
  readonly label: string;
  /** The value; NaN while the field is empty. */
  readonly value: number;
  /** Called with the new value. */
  readonly onChange: (value: number) => void;
}

/**
 * One number field. It has no bounds of its own: a field that clamps changes what the person typed without saying so, so the server judges the number and its sentence shows.
 *
 * @param props - The label and the value.
 * @param props.label - The label.
 * @param props.value - The value; NaN while the field is empty.
 * @param props.onChange - Called with the new value.
 * @returns The field.
 */
function CountField({ label, value, onChange }: CountFieldProps): JSX.Element {
  return (
    <NumberField
      className="field"
      value={value}
      onChange={onChange}
      formatOptions={{ useGrouping: false }}
    >
      <Label>{label}</Label>
      <Input />
    </NumberField>
  );
}

/**
 * Renders the form with the server's defaults. The server judges the numbers; its refusal shows
 * as it wrote it and the form stays.
 *
 * @param props - The table and the close handler.
 * @param props.place - The table.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export function MaintainDialog({ place, onClose }: MaintainDialogProps): JSX.Element {
  const { t } = useTranslation();
  const [keepDays, setKeepDays] = useState(MAINTENANCE_DEFAULTS.keepDays);
  const [keepLast, setKeepLast] = useState(MAINTENANCE_DEFAULTS.keepLast);
  const [olderThanHours, setOlderThanHours] = useState(MAINTENANCE_DEFAULTS.olderThanHours);
  return (
    <QueuedRunDialog
      place={place}
      work="maintain"
      complete={![keepDays, keepLast, olderThanHours].some(Number.isNaN)}
      submit={(dryRun) => maintainTable(place, { keepDays, keepLast, dryRun, olderThanHours })}
      onClose={onClose}
    >
      <CountField
        label={t("table.actions.maintain.keepDays")}
        value={keepDays}
        onChange={setKeepDays}
      />
      <CountField
        label={t("table.actions.maintain.keepLast")}
        value={keepLast}
        onChange={setKeepLast}
      />
      <CountField
        label={t("table.actions.maintain.olderThanHours")}
        value={olderThanHours}
        onChange={setOlderThanHours}
      />
    </QueuedRunDialog>
  );
}
