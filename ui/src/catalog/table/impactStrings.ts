/**
 * The strings of "If this table changes" and of a column's "Used by", registered with i18next
 * when the module runs.
 *
 * @remarks
 * They load with the chunk that shows them, not with the table's page. Each module that writes
 * one of them imports this module, so they are in place before it renders.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./impact.en.json";

i18next.addResourceBundle("en", "translation", { table: { impact: strings } }, true, false);
