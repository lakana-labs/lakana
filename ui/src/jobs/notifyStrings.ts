/**
 * The strings of a webhook's deliveries (the test of a job's webhook, a run's notifications),
 * registered with i18next when the module runs.
 *
 * @remarks
 * Each module that writes one of them imports this module, so they are in place before it
 * renders.
 * @packageDocumentation
 */
import i18next from "i18next";

import "./jobStrings";
import strings from "./notify.en.json";

i18next.addResourceBundle("en", "translation", { jobs: { notify: strings } }, true, false);
