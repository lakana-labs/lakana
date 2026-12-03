/**
 * The strings of Settings › Package indexes and of an index's page, registered with i18next when
 * the module runs.
 *
 * @remarks
 * They load with Package indexes, never with the first visit. Each module that writes one of
 * them imports this module.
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
