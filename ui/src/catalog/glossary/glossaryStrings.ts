/**
 * The strings of the Catalog's Glossary view, registered with i18next when the module runs.
 *
 * @remarks
 * They load with the views' chunk, never with the first visit; the view's tab and its search
 * field's label are eager words in `i18n/en.json`. Each module of the glossary that writes one
 * of these imports this module.
 * @packageDocumentation
 */
import i18next from "i18next";

import glossary from "./glossary.en.json";

i18next.addResourceBundle("en", "translation", { catalog: { glossary } }, true, false);
