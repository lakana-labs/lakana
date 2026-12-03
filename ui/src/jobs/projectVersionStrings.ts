/**
 * The strings of a project version's page, registered with i18next when the module runs.
 *
 * @remarks
 * They load with the page's chunk, not with the Jobs screen's. Each module of the page that
 * writes one of them imports this module, so they are in place before the page renders.
 * @packageDocumentation
 */
import i18next from "i18next";

import strings from "./projectVersion.en.json";
import "./jobStrings";

i18next.addResourceBundle("en", "translation", { jobs: { version: strings } }, true, false);
