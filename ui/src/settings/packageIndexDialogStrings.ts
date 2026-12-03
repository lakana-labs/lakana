/**
 * The strings of Add index, Edit and Remove, registered with i18next when the module runs.
 *
 * @remarks
 * They load with the dialogs, when one is first opened; the list's strings, which the dialogs
 * use too, come with them.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./packageIndexDialogs.en.json";
import "./packageIndexStrings";

i18next.addResourceBundle(
  "en",
  "translation",
  { settings: { packageIndexes: { dialogs: strings } } },
  true,
  false,
);
