/**
 * The strings of the Models area, registered with i18next when the module runs.
 *
 * @remarks
 * They load with the area's chunk, not with the first visit. Each module of the area that writes
 * one of them imports this module, so they are in place before the area renders and no string
 * shows untranslated.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./models.en.json";

i18next.addResourceBundle("en", "translation", { models: strings }, true, false);
