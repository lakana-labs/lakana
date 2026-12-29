/**
 * The dialogs of Settings › Package indexes: Add index on the list, Edit and Remove on an
 * index's page. They load on demand, when one is first opened.
 *
 * @remarks
 * Add and Edit ask for the passkey touch first when the last one is old (`guarded` in
 * `src/api`); a cancelled touch sends nothing and leaves the dialog open with its sentence.
 * Remove asks for no touch, only for the index's name typed, as deleting a repository or an
 * environment does. The credential secret is named here,
 * never its values. A refusal the server words (a name or URL taken, a URL with a user name, a
 * secret it will not bind) stays in the dialog beside the field it concerns, with everything
 * typed kept; a server that does not answer gets the error state with Try again, never a
 * sentence that blames what was typed.
 * @packageDocumentation
 */
import { type JSX, type RefObject, useRef, useState } from "react";
import {
  Button,
  FieldError,
  Form,
  Heading,
  Input,
  Label,
  Text,
  TextField,
} from "react-aria-components";
import { useTranslation } from "react-i18next";

import {
  ApiError,
  createPackageIndex,
  deletePackageIndex,
  type PackageIndexChanges,
  type PackageIndexOut,
  updatePackageIndex,
} from "../api";
import { ConfirmRow, useConfirm } from "../catalog/actions/ConfirmRow";
import { ReadFailed } from "../catalog/ReadFailed";
import { ActionDialog } from "../shell/ActionDialog";
import { PendingButton } from "../shell/PendingButton";
import { markedText } from "../shell/VisibleText";
import { type Attempt, AttemptStatus, useAttempt } from "../sign-in/Attempt";
import { problemText, serverBusy } from "../sign-in/messages";
import "./packageIndexDialogStrings";
import { TypedName } from "./TypedName";

const P = "settings.packageIndexes";
const D = `${P}.dialogs`;

/** Properties of every dialog of Package indexes. */
export interface PackageIndexDialogProps {
  /** Called once the change is made, with the index as it is now; null once it is gone. */
  readonly onDone: (index: PackageIndexOut | null) => void;
  /** Closes the dialog without a change. */
  readonly onClose: () => void;
}

/** Properties of Add index, which always ends with an index. */
export interface AddPackageIndexDialogProps {
  /** Called with the index once it is added. */
  readonly onDone: (index: PackageIndexOut) => void;
  /** Closes the dialog without a change. */
  readonly onClose: () => void;
}

/** Properties of Edit and Remove, which act on one index. */
export interface IndexDialogProps extends PackageIndexDialogProps {
  /** The index. */
  readonly index: PackageIndexOut;
}

/** A field of Add or Edit. */
type IndexField = "name" | "url" | "credential_secret";

/**
 * The field of the dialog a refusal concerns, as the server names it in the problem's `field`;
 * null for one that names none, or a field the dialog does not show.
 *
 * @param failure - What the request threw.
 * @param fields - The dialog's fields.
 * @returns The field, or null.
 */
function refusalField(failure: unknown, fields: readonly IndexField[]): IndexField | null {
  if (!(failure instanceof ApiError)) return null;
  return fields.find((field) => field === failure.field) ?? null;
}

/**
 * Whether a request failed because the server did not answer, failed itself or was busy: no
 * refusal, and nothing the person typed is wrong.
 *
 * @param failure - What the request threw.
 * @returns Whether to show the error state.
 */
function isOutage(failure: unknown): boolean {
  return failure instanceof ApiError && (failure.status === 0 || failure.status >= 500);
}

/** A write of one dialog, with its refusal placed. */
interface IndexWrite {
  /** True while the request runs. */
  readonly busy: boolean;
  /** The attempt as the form shows it: without a refusal shown beside a field or as an outage. */
  readonly shown: Attempt;
  /**
   * Why the error state with Try again shows: the server did not answer (`silent`), or it was
   * busy and did nothing (`busy`); null without one.
   */
  readonly outage: "silent" | "busy" | null;
  /** A 404 where the dialog asked for it: the index it acts on is gone. */
  readonly gone: boolean;
  /** The server's refusal beside a field, or null. */
  readonly refusalOf: (field: IndexField) => string | null;
  /** Forgets the refusal beside a field, once the field changes. */
  readonly forget: (field: IndexField) => void;
  /** Sends the write once. */
  readonly run: (action: () => Promise<void>) => void;
}

/**
 * A write whose refusal is placed beside the field the server names (one of `fields`), above the
 * form when it names none, or as the error state when the server did not answer.
 *
 * @param fields - The dialog's fields.
 * @param options - How the dialog shows a 404.
 * @param options.goneOn404 - Whether a 404 says that the index is gone (`gone`), for a dialog
 *   that acts on one; otherwise it is a refusal above the form.
 * @returns The write.
 */
function useIndexWrite(
  fields: readonly IndexField[],
  { goneOn404 }: { readonly goneOn404: boolean },
): IndexWrite {
  const { t } = useTranslation();
  const attempt = useAttempt();
  const [refusal, setRefusal] = useState<{ field: IndexField; text: string } | null>(null);
  const [outage, setOutage] = useState<IndexWrite["outage"]>(null);
  const [gone, setGone] = useState(false);
  // Whether the last failure is shown elsewhere than above the form: beside a field (even once
  // that field changed and its refusal is forgotten), as the error state, or as gone.
  const [placed, setPlaced] = useState(false);
  return {
    busy: attempt.busy,
    shown: placed ? { ...attempt, error: null, addPasskey: false } : attempt,
    outage,
    gone,
    refusalOf: (field) => (refusal?.field === field ? refusal.text : null),
    forget: (field) => {
      if (refusal?.field === field) setRefusal(null);
    },
    run: (action) => {
      setRefusal(null);
      setOutage(null);
      setPlaced(false);
      attempt.run(action, (failure) => {
        const text = problemText(t, failure);
        const field = refusalField(failure, fields);
        if (isOutage(failure)) setOutage(serverBusy(failure) ? "busy" : "silent");
        else if (goneOn404 && failure instanceof ApiError && failure.status === 404) setGone(true);
        else if (field !== null) setRefusal({ field, text });
        else return text;
        setPlaced(true);
        return text;
      });
    },
  };
}

/** Properties of {@link IndexTextField}. */
interface IndexTextFieldProps {
  /** Its label. */
  readonly label: string;
  /** What it says below the field. */
  readonly help: string;
  /** Its value. */
  readonly value: string;
  /** Called with the new value. */
  readonly onChange: (value: string) => void;
  /** The server's refusal beside it, announced; null for none. */
  readonly refusal: string | null;
  /** The sentence that it is empty, once Add or Save found it so; null otherwise. */
  readonly missing: string | null;
  /** The input, focused when it is the first empty one. */
  readonly inputRef?: RefObject<HTMLInputElement | null>;
}

/**
 * One text field of Add or Edit, with what is wrong with it beneath.
 *
 * @param props - The label, the help, the value, the change and what is wrong.
 * @param props.label - Its label.
 * @param props.help - What it says below the field.
 * @param props.value - Its value.
 * @param props.onChange - Called with the new value.
 * @param props.refusal - The server's refusal beside it.
 * @param props.missing - The sentence that it is empty.
 * @param props.inputRef - The input.
 * @returns The field.
 */
function IndexTextField({
  label,
  help,
  value,
  onChange,
  refusal,
  missing,
  inputRef,
}: IndexTextFieldProps): JSX.Element {
  return (
    <TextField
      className="field"
      value={value}
      isInvalid={refusal !== null || missing !== null}
      onChange={onChange}
    >
      <Label>{label}</Label>
      <Input ref={inputRef} autoComplete="off" spellCheck={false} />
      <Text slot="description">{help}</Text>
      <FieldError>{refusal === null ? missing : <span role="alert">{refusal}</span>}</FieldError>
    </TextField>
  );
}

/** Properties of {@link WriteFoot}. */
interface WriteFootProps {
  /** The write. */
  readonly write: IndexWrite;
  /** Sends the write again. */
  readonly onRetry: () => void;
}

/**
 * What the write says under the buttons: that it waits, a refusal of the whole step, or the
 * error state with Try again.
 *
 * @param props - The write and the way to send it again.
 * @param props.write - The write.
 * @param props.onRetry - Sends it again.
 * @returns The foot.
 */
function WriteFoot({ write, onRetry }: WriteFootProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <>
      <AttemptStatus attempt={write.shown} waiting={t("common.working")} />
      {write.outage !== null && (
        <ReadFailed
          message={t(write.outage === "busy" ? "errors.serverBusy" : `${D}.outage`)}
          onRetry={onRetry}
        />
      )}
    </>
  );
}

/** What Add offers, as typed. */
type AddTyped = Record<IndexField, string>;

/**
 * Add index: its name, its URL and, optionally, the name of the secret that holds its
 * credential. It goes to the new index's page once added.
 *
 * @param props - What to call.
 * @param props.onDone - Called with the index once it is added.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export function AddPackageIndexDialog({
  onDone,
  onClose,
}: AddPackageIndexDialogProps): JSX.Element {
  const { t } = useTranslation();
  const write = useIndexWrite(["name", "url", "credential_secret"], { goneOn404: false });
  const [typed, setTyped] = useState<AddTyped>({ name: "", url: "", credential_secret: "" });
  const [checked, setChecked] = useState(false);
  const nameInput = useRef<HTMLInputElement>(null);
  const urlInput = useRef<HTMLInputElement>(null);
  const field = (name: IndexField) => (value: string) => {
    write.forget(name);
    setTyped((previous) => ({ ...previous, [name]: value }));
  };
  const empty = (name: "name" | "url"): boolean => typed[name].trim() === "";
  const missing = (name: "name" | "url"): string | null =>
    checked && empty(name) ? t(`${D}.${name}Missing`) : null;
  const submit = (): void => {
    setChecked(true);
    if (empty("name") || empty("url")) {
      (empty("name") ? nameInput : urlInput).current?.focus();
      return;
    }
    const secret = typed.credential_secret.trim();
    write.run(async () => {
      const index = await createPackageIndex({
        name: typed.name.trim(),
        url: typed.url.trim(),
        credential_secret: secret === "" ? null : secret,
      });
      onDone(index);
    });
  };
  return (
    <ActionDialog onClose={onClose}>
      <Form
        autoComplete="off"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        <Heading slot="title">{t(`${D}.addTitle`)}</Heading>
        <IndexTextField
          label={t(`${D}.name`)}
          help={t(`${D}.nameHelp`)}
          value={typed.name}
          onChange={field("name")}
          refusal={write.refusalOf("name")}
          missing={missing("name")}
          inputRef={nameInput}
        />
        <IndexTextField
          label={t(`${D}.url`)}
          help={t(`${D}.urlHelp`)}
          value={typed.url}
          onChange={field("url")}
          refusal={write.refusalOf("url")}
          missing={missing("url")}
          inputRef={urlInput}
        />
        <IndexTextField
          label={t(`${D}.secret`)}
          help={t(`${D}.secretHelp`)}
          value={typed.credential_secret}
          onChange={field("credential_secret")}
          refusal={write.refusalOf("credential_secret")}
          missing={null}
        />
        <div className="step-actions">
          <PendingButton type="submit" className="button button-primary" pending={write.busy}>
            {t(`${D}.addSubmit`)}
          </PendingButton>
          <Button className="button" onPress={onClose}>
            {t("dialog.cancel")}
          </Button>
        </div>
        <WriteFoot write={write} onRetry={submit} />
      </Form>
    </ActionDialog>
  );
}

/** What Edit offers, as typed. */
type EditTyped = Record<"url" | "credential_secret", string>;

/**
 * The changes between the index and what was typed: only the fields that differ, an emptied
 * secret as null.
 *
 * @param index - The index.
 * @param typed - What was typed.
 * @returns The changes.
 */
function changesOf(index: PackageIndexOut, typed: EditTyped): PackageIndexChanges {
  const url = typed.url.trim();
  const secret = typed.credential_secret.trim() === "" ? null : typed.credential_secret.trim();
  return {
    ...(url === index.url ? {} : { url }),
    ...(secret === index.credential_secret ? {} : { credential_secret: secret }),
  };
}

/**
 * Edit: the URL and the credential secret's name, prefilled. Only what changed is sent; with
 * nothing changed the dialog closes without a request. An index removed meanwhile (404) says so,
 * with the way back to the list (`onDone(null)`).
 *
 * @param props - The index and what to call.
 * @param props.index - The index.
 * @param props.onDone - Called with the index once it is saved; with null once it is found gone.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export function EditPackageIndexDialog({ index, onDone, onClose }: IndexDialogProps): JSX.Element {
  const { t } = useTranslation();
  const write = useIndexWrite(["url", "credential_secret"], { goneOn404: true });
  const [typed, setTyped] = useState<EditTyped>({
    url: index.url,
    credential_secret: index.credential_secret ?? "",
  });
  const [checked, setChecked] = useState(false);
  const urlInput = useRef<HTMLInputElement>(null);
  const field = (name: keyof EditTyped) => (value: string) => {
    write.forget(name);
    setTyped((previous) => ({ ...previous, [name]: value }));
  };
  const urlEmpty = typed.url.trim() === "";
  const submit = (): void => {
    setChecked(true);
    if (urlEmpty) {
      urlInput.current?.focus();
      return;
    }
    const changes = changesOf(index, typed);
    if (Object.keys(changes).length === 0) {
      onClose();
      return;
    }
    write.run(async () => {
      onDone(await updatePackageIndex(index.name, changes));
    });
  };
  const title = (
    <Heading slot="title">{t(`${D}.editTitle`, { name: markedText(index.name) })}</Heading>
  );
  if (write.gone) {
    const back = (): void => {
      onDone(null);
    };
    return (
      <ActionDialog onClose={back}>
        {title}
        <p className="step-error" role="alert">
          {t(`${D}.editGone`)}
        </p>
        <div className="step-actions">
          <Button className="button button-primary" onPress={back}>
            {t(`${P}.back`)}
          </Button>
        </div>
      </ActionDialog>
    );
  }
  return (
    <ActionDialog onClose={onClose}>
      <Form
        autoComplete="off"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {title}
        <IndexTextField
          label={t(`${D}.url`)}
          help={t(`${D}.urlHelp`)}
          value={typed.url}
          onChange={field("url")}
          refusal={write.refusalOf("url")}
          missing={checked && urlEmpty ? t(`${D}.urlMissing`) : null}
          inputRef={urlInput}
        />
        <IndexTextField
          label={t(`${D}.secret`)}
          help={t(`${D}.editSecretHelp`)}
          value={typed.credential_secret}
          onChange={field("credential_secret")}
          refusal={write.refusalOf("credential_secret")}
          missing={null}
        />
        <div className="step-actions">
          <PendingButton type="submit" className="button button-primary" pending={write.busy}>
            {t(`${D}.save`)}
          </PendingButton>
          <Button className="button" onPress={onClose}>
            {t("dialog.cancel")}
          </Button>
        </div>
        <WriteFoot write={write} onRetry={submit} />
      </Form>
    </ActionDialog>
  );
}

/**
 * Remove: names the index and says what stops, then removes it once its name is typed, without a
 * touch.
 * An index already gone says so, and Done goes on as if it were removed here.
 *
 * @param props - The index and what to call.
 * @param props.index - The index.
 * @param props.onDone - Called with null once it is removed or found gone.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
export function RemovePackageIndexDialog({
  index,
  onDone,
  onClose,
}: IndexDialogProps): JSX.Element {
  const { t } = useTranslation();
  const write = useIndexWrite([], { goneOn404: true });
  const [typed, setTyped] = useState("");
  const confirm = useConfirm({
    busy: write.busy,
    disabled: typed !== index.name,
    onConfirm: () => {
      write.run(async () => {
        await deletePackageIndex(index.name);
        onDone(null);
      });
    },
  });
  const finish = (): void => {
    onDone(null);
  };
  return (
    <ActionDialog onClose={write.gone ? finish : onClose}>
      <Heading slot="title">{t(`${D}.removeTitle`, { name: markedText(index.name) })}</Heading>
      <p>{t(`${D}.removeBody`)}</p>
      {write.gone ? (
        <>
          <p className="step-status" role="status">
            {t(`${D}.gone`)}
          </p>
          <div className="step-actions">
            <Button className="button button-primary" onPress={finish}>
              {t("dialog.done")}
            </Button>
          </div>
        </>
      ) : (
        <>
          <TypedName
            label={t(`${D}.removeType`, { name: markedText(index.name) })}
            value={typed}
            onChange={setTyped}
          />
          <ConfirmRow
            attempt={write.shown}
            label={t(`${D}.removeSubmit`)}
            confirm={confirm}
            onCancel={onClose}
          />
          {write.outage !== null && (
            <ReadFailed
              message={t(write.outage === "busy" ? "errors.serverBusy" : `${D}.removeOutage`)}
              onRetry={confirm.press}
            />
          )}
        </>
      )}
    </ActionDialog>
  );
}
