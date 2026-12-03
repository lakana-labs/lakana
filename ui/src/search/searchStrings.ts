/**
 * The search's strings, registered with i18next when the module runs.
 *
 * @remarks
 * They load with the results page's chunk and the palette's search module, never with the first
 * visit. Each module of the search that writes one of these imports this module.
 * @packageDocumentation
 */
import i18next from "i18next";

import search from "./search.en.json";

i18next.addResourceBundle("en", "translation", { search }, true, false);
