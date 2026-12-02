/**
 * The strings of a task's history across its job's runs, registered with i18next when the module
 * runs.
 *
 * @remarks
 * The history's lazy module imports this module, so they are in place before it renders, and
 * they load with its chunk only.
 * @packageDocumentation
 */
import i18next from "i18next";

import "./jobStrings";
import strings from "./taskHistory.en.json";

i18next.addResourceBundle("en", "translation", { jobs: { taskHistory: strings } }, true, false);
