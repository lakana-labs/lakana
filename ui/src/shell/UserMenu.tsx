/**
 * The menu under the signed-in person's name: theme, the interface language once there are two,
 * the profile picture, passkeys and sessions, and signing out.
 *
 * @packageDocumentation
 */
import { type JSX, lazy, Suspense, useId, useState } from "react";
import {
  Button,
  Header,
  Menu,
  MenuItem,
  MenuSection,
  MenuTrigger,
  Popover,
} from "react-aria-components";
import { Trans, useTranslation } from "react-i18next";

import { usePreferences } from "../preferences/PreferencesProvider";
import { Avatar } from "../profile/Avatar";
import {
  INTERFACE_LANGUAGES,
  type Language,
  type Preferences,
  type Theme,
} from "../preferences/preferences";
import { problemText } from "../sign-in/messages";
import { useSession } from "../sign-in/SessionProvider";
import { useMe } from "./me";
import { VisibleText } from "./VisibleText";
import type { MessageKey } from "../i18n/messageKey";

const PictureDialog = lazy(async () => {
  const { PictureDialog: loaded } = await import("../profile/PictureDialog");
  return { default: loaded };
});

const TextLanguageDialog = lazy(async () => {
  const { TextLanguageDialog: loaded } = await import("../profile/TextLanguageDialog");
  return { default: loaded };
});

/** One value of a {@link ChoiceSection}. */
interface ChoiceOption<T extends string> {
  /** The value. */
  readonly value: T;
  /** The key of its name. */
  readonly name: MessageKey;
}

/** The themes and their names, in menu order. */
const THEMES: readonly ChoiceOption<Theme>[] = [
  { value: "system", name: "shell.themes.system" },
  { value: "light", name: "shell.themes.light" },
  { value: "dark", name: "shell.themes.dark" },
];

/** The languages and their names, in menu order. */
const LANGUAGES: readonly ChoiceOption<Language>[] = INTERFACE_LANGUAGES.map((value) => ({
  value,
  name: `shell.languages.${value}`,
}));

/** Properties of {@link ChoiceSection}. */
interface ChoiceSectionProps<K extends keyof Preferences> {
  /** The preference the section chooses. */
  readonly field: K;
  /** The section's heading. */
  readonly label: string;
  /** The values, in menu order. */
  readonly options: readonly ChoiceOption<Preferences[K]>[];
}

/**
 * One section of single-choice items for one preference.
 *
 * @param props - The preference, the heading and the values.
 * @param props.field - The preference.
 * @param props.label - The heading.
 * @param props.options - The values.
 * @returns The section.
 */
function ChoiceSection<K extends keyof Preferences>({
  field,
  label,
  options,
}: ChoiceSectionProps<K>): JSX.Element {
  const { t } = useTranslation();
  const [preferences, update] = usePreferences();
  return (
    <MenuSection
      className="menu-section"
      selectionMode="single"
      disallowEmptySelection
      selectedKeys={[preferences[field]]}
    >
      <Header className="menu-header">{label}</Header>
      {options.map(({ value, name }) => (
        <MenuItem
          className="menu-item"
          key={value}
          id={value}
          onAction={() => {
            update({ [field]: value });
          }}
        >
          {/* The check mark is drawn here, not by ::before on the item, so it stays out of the name. */}
          <span className="menu-check" aria-hidden="true" />
          {t(name)}
        </MenuItem>
      ))}
    </MenuSection>
  );
}

/**
 * Renders the user menu at the bottom of the sidebar. Its button always shows who is signed in,
 * with their picture or initials; the menu holds the personal preferences, one's profile picture,
 * passkeys and sessions, and signing out, here or on every device.
 *
 * @returns The menu, and what went wrong when signing out did not work.
 */
export function UserMenu(): JSX.Element {
  const { t } = useTranslation();
  const session = useSession();
  const title = useId();
  const [error, setError] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [choosing, setChoosing] = useState(false);
  // Where the new language of table and column texts shows, said once it is saved.
  const [said, setSaid] = useState("");
  const me = useMe();
  const displayName = session.session?.display_name ?? null;
  const name = displayName ?? session.session?.name ?? "";
  const end = (ending: () => Promise<void>): void => {
    setError(null);
    ending().catch((failure: unknown) => {
      setError(t("shell.signOutFailed", { detail: problemText(t, failure) }));
    });
  };
  return (
    <div className="user-menu">
      <MenuTrigger>
        {/* The name is what shows; "Signed in as" is visually hidden around it. Not an
            aria-label: the initials are text, and a label must contain all that shows (2.5.3). */}
        <Button className="user-menu-button">
          <Avatar name={me.name} displayName={displayName} etag={me.picture} size={24} />
          <Trans
            t={t}
            i18nKey="shell.signedInAs"
            components={{
              hidden: <span className="visually-hidden" />,
              name: <VisibleText text={name} />,
            }}
          />
        </Button>
        <Popover className="float" placement="top start">
          <p className="menu-title" id={title}>
            {t("shell.preferences")}
          </p>
          {/* Named by its title, not by the trigger: the trigger says who is signed in. */}
          <Menu className="menu" aria-labelledby={title}>
            <ChoiceSection field="theme" label={t("shell.theme")} options={THEMES} />
            {/* A choice of one is no choice: the group comes with a second interface language. */}
            {INTERFACE_LANGUAGES.length > 1 && (
              <ChoiceSection field="language" label={t("shell.language")} options={LANGUAGES} />
            )}
            <MenuSection className="menu-section">
              <Header className="menu-header">{t("shell.account")}</Header>
              <MenuItem
                className="menu-item"
                id="picture"
                onAction={() => {
                  setPicking(true);
                }}
              >
                <span className="menu-check" aria-hidden="true" />
                {t("profile.menuItem")}
              </MenuItem>
              <MenuItem
                className="menu-item"
                id="text-language"
                onAction={() => {
                  setSaid("");
                  setChoosing(true);
                }}
              >
                <span className="menu-check" aria-hidden="true" />
                {t("shell.textLanguage")}
              </MenuItem>
              <MenuItem className="menu-item" id="account" href="/account">
                <span className="menu-check" aria-hidden="true" />
                {t("account.title")}
              </MenuItem>
              <MenuItem
                className="menu-item"
                id="sign-out"
                onAction={() => {
                  end(session.signOut);
                }}
              >
                <span className="menu-check" aria-hidden="true" />
                {t("shell.signOut")}
              </MenuItem>
              <MenuItem
                className="menu-item"
                id="sign-out-everywhere"
                onAction={() => {
                  end(session.signOutEverywhere);
                }}
              >
                <span className="menu-check" aria-hidden="true" />
                {t("shell.signOutEverywhere")}
              </MenuItem>
            </MenuSection>
          </Menu>
        </Popover>
      </MenuTrigger>
      {picking && (
        <Suspense fallback={null}>
          <PictureDialog
            name={me.name}
            displayName={displayName}
            etag={me.picture}
            onClose={() => {
              setPicking(false);
            }}
          />
        </Suspense>
      )}
      {choosing && (
        <Suspense fallback={null}>
          <TextLanguageDialog
            onClose={() => {
              setChoosing(false);
            }}
            onSaved={setSaid}
          />
        </Suspense>
      )}
      <p className="visually-hidden" aria-live="polite">
        {said}
      </p>
      {error !== null && (
        <p className="user-menu-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
