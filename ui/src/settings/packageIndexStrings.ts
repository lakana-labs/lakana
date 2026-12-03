/**
 * The strings of Settings › Package indexes, registered with i18next when the module runs.
 *
 * @remarks
 * They load with Package indexes, never with the first visit. An index's page and the dialogs
 * bring their own (`packageIndexPageStrings.ts`, `packageIndexDialogStrings.ts`), and these come
 * with them.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./packageIndexes.en.json";

i18next.addResourceBundle(
  "en",
  "translation",
  { settings: { packageIndexes: strings } },
  true,
  false,
);
