/**
 * The strings of a model's Compare page, registered with i18next when the module runs, beside
 * the area's own (`modelStrings`).
 *
 * @remarks
 * They load with the Compare page's chunk, not with the area's. Each module of the page that
 * writes one of them imports this module, so they are in place before the page renders.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./compare.en.json";
import "./modelStrings";

i18next.addResourceBundle("en", "translation", { models: strings }, true, false);
