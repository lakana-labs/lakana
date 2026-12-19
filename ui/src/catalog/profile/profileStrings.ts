/**
 * The strings of a column's profile, registered with i18next when the module runs.
 *
 * @remarks
 * They load with the chunk that shows a profile, not with the first visit. Each module that
 * writes one of them imports this module, so they are in place before it renders.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./profile.en.json";

i18next.addResourceBundle("en", "translation", { columnProfile: strings }, true, false);
