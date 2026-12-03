/**
 * The strings of the language dialog in the user menu, registered with i18next when the module
 * runs.
 *
 * @remarks
 * They load with the dialog's chunk, never with the first visit; the menu item's own words are
 * eager, in `i18n/en.json`. Each module that writes one of these imports this module.
 * @packageDocumentation
 */
import i18next from "i18next";

import textLanguage from "./textLanguage.en.json";

i18next.addResourceBundle("en", "translation", { textLanguage }, true, false);
