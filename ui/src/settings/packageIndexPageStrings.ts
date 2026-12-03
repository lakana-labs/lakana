/**
 * The strings of a package index's page and its credentials, registered with i18next when the
 * module runs.
 *
 * @remarks
 * They load with the page, never with the list; the list's strings, which the page uses too,
 * come with them.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./packageIndexPage.en.json";
import "./packageIndexStrings";

i18next.addResourceBundle(
  "en",
  "translation",
  { settings: { packageIndexes: strings } },
  true,
  false,
);
