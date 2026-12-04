/**
 * The dialog that chooses the language of table and column texts, a preference kept for the
 * person on the server and used by the lakana command line too; loaded when it is first opened.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback, useState } from "react";
import {
  Button,
  Heading,
  Label,
  RadioButton,
  RadioField,
  RadioGroup,
  Text,
} from "react-aria-components";
import { useTranslation } from "react-i18next";

import { getCatalogLanguages, getTextLanguage, setTextLanguage } from "../api";
import { ReadFailed } from "../catalog/ReadFailed";
import { languageName } from "../i18n/languageName";
import { ActionDialog } from "../shell/ActionDialog";
import { PendingButton } from "../shell/PendingButton";
import { textLanguageSaved } from "../shell/textLanguage";
import { useRecordedRead } from "../shell/useRecordedRead";
import { markedText } from "../shell/VisibleText";
import { AttemptStatus, useAttempt } from "../sign-in/Attempt";
import "./textLanguage.css";
import "./textLanguageStrings";

/**
 * The value of the Automatic choice. Longer than any language tag (at most eight letters per
 * subtag part and no such word), so it can never be one.
 */
const AUTOMATIC = "automatic-by-browser";

/** What the dialog read when it opened. */
interface Read {
  /** The language stored for the person, or null for Automatic. */
  readonly stored: string | null;
  /** The main language of the instance. */
  readonly main: string;
  /** The languages the catalog has texts in. */
  readonly languages: readonly string[];
}

/** Properties of {@link TextLanguageDialog}. */
export interface TextLanguageDialogProps {
  /** Closes the dialog. */
  readonly onClose: () => void;
  /** Called with the sentence that says where the new language shows, once it is saved. */
  readonly onSaved: (said: string) => void;
}

/** Properties of the part that holds the choices. */
interface FormProps extends TextLanguageDialogProps {
  /** What the dialog read. */
  readonly read: Read;
}

/**
 * The choices and the buttons.
 *
 * @param props - What was read and the handlers.
 * @param props.read - The stored language, the main language and the languages.
 * @param props.onClose - Closes the dialog.
 * @param props.onSaved - Tells where the new language shows.
 * @returns The group of choices and Cancel and Save.
 */
function Form({ read, onClose, onSaved }: FormProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const attempt = useAttempt();
  const [choice, setChoice] = useState(read.stored ?? AUTOMATIC);
  const name = (tag: string): string => markedText(languageName(tag, i18n.language));
  // A language stored from the command line, in which no table or term has texts yet.
  const missing =
    read.stored !== null && !read.languages.includes(read.stored) ? read.stored : null;
  const tags = missing === null ? read.languages : [...read.languages, missing];
  const save = (): void => {
    const language = choice === AUTOMATIC ? null : choice;
    if (language === read.stored) {
      onClose();
      return;
    }
    attempt.run(async () => {
      await setTextLanguage(language);
      // The open page reads its catalog texts again, in the language just saved.
      textLanguageSaved();
      onSaved(
        language === null
          ? t("textLanguage.savedAutomatic")
          : t("textLanguage.saved", { language: name(language) }),
      );
      onClose();
    });
  };
  return (
    <div className="text-language">
      <RadioGroup className="field" value={choice} onChange={setChoice} isDisabled={attempt.busy}>
        <Label>{t("textLanguage.title")}</Label>
        <RadioField className="radio-field" value={AUTOMATIC}>
          <RadioButton className="radio">{t("textLanguage.automatic")}</RadioButton>
          <Text slot="description">
            {t("textLanguage.automaticHint", {
              browser: name(navigator.language),
              main: name(read.main),
            })}
          </Text>
        </RadioField>
        {tags.map((tag) => (
          <RadioField className="radio-field" key={tag} value={tag}>
            <RadioButton className="radio">
              {name(tag)}
              {name(tag) !== markedText(tag) && (
                <>
                  {" "}
                  <span className="text-language-tag">{markedText(tag)}</span>
                </>
              )}
            </RadioButton>
            {tag === missing && <Text slot="description">{t("textLanguage.noTexts")}</Text>}
          </RadioField>
        ))}
      </RadioGroup>
      <div className="step-actions">
        <Button className="button" isDisabled={attempt.busy} onPress={onClose}>
          {t("textLanguage.cancel")}
        </Button>
        <PendingButton className="button button-primary" pending={attempt.busy} onPress={save}>
          {t("textLanguage.save")}
        </PendingButton>
      </div>
      <AttemptStatus attempt={attempt} waiting={t("common.working")} />
    </div>
  );
}

/**
 * Renders the dialog. It reads the stored language and the languages together when it opens, and
 * keeps that one read while it is open, so a switch of the interface's language reads nothing
 * again. Saving reads nothing: the pages opened next show the new language.
 *
 * @param props - The handlers.
 * @param props.onClose - Closes the dialog.
 * @param props.onSaved - Tells where the new language shows.
 * @returns The dialog.
 */
export function TextLanguageDialog({ onClose, onSaved }: TextLanguageDialogProps): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(async (): Promise<Read> => {
    const [stored, catalog] = await Promise.all([getTextLanguage(), getCatalogLanguages()]);
    return { stored, main: catalog.main_language, languages: catalog.languages };
  }, []);
  const resource = useRecordedRead(load);
  return (
    <ActionDialog onClose={onClose}>
      <Heading slot="title">{t("textLanguage.title")}</Heading>
      <p>{t("textLanguage.intro")}</p>
      {resource.data !== undefined ? (
        <Form read={resource.data} onClose={onClose} onSaved={onSaved} />
      ) : resource.error !== null ? (
        <ReadFailed message={resource.error} onRetry={resource.reload} />
      ) : (
        <p className="step-status">{t("session.loading")}</p>
      )}
    </ActionDialog>
  );
}
