/**
 * The forms of a lookup by a value the server may add to, each without a check, for
 * `open-values.test.ts`: the line after each `// refused:` comment must be the one the rule
 * `lakana/open-values` reports. The lint run ignores this directory; the test lints it on purpose.
 *
 * @packageDocumentation
 */
import i18next, { type TFunction } from "i18next";
import { type JSX, useState } from "react";
import { Trans } from "react-i18next";

import type { AttentionKind } from "../../src/api";
import type { MessageKey } from "../../src/i18n/messageKey";
import type { StatusKind } from "../../src/status/status";

/** What the server sent. */
interface Row {
  readonly kind: AttentionKind;
  readonly state: string;
}

/** The interface's own copy of the kinds, which a newer server's kind is none of. */
type OwnKind = "run_failed" | "table_late";

const KINDS: Readonly<Record<string, StatusKind>> = { run_failed: "failed" };
const words: Readonly<Record<string, string>> = { run_failed: "home.failed" };

export const REFUSED = {
  template: (t: TFunction, row: Row): string =>
    // refused: a key built in a template
    t(`home.kinds.${row.kind}`),
  text: (t: TFunction, row: Row): string =>
    // refused: a key built from a text
    t(`home.states.${row.state}`),
  joined: (t: TFunction, row: Row): string =>
    // refused: a key joined with +
    t("home.kinds." + row.kind),
  joinedTemplate: (t: TFunction, row: Row): string =>
    // refused: a backtick literal joined with +
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-template-expression
    t(`home.kinds.` + row.kind),
  wrapped: (t: TFunction, row: Row): string =>
    // refused: a call that is wrapped
    t(`home.attention.kinds.of.a.row.that.is.long.enough.to.wrap.the.call.over.lines.${row.kind}`, {
      count: 1,
    }),
  variable: (t: TFunction, row: Row): string => {
    const key = `home.kinds.${row.kind}`;
    // refused: a key held in a variable
    return t(key);
  },
  renamed: (translate: TFunction, row: Row): string =>
    // refused: the translation function under another name
    translate(`home.kinds.${row.kind}`),
  member: (row: Row): string =>
    // refused: i18next's own t
    i18next.t(`home.kinds.${row.kind}`),
  listed: (t: TFunction, row: Row): string =>
    // refused: one key of a list of keys
    t([`home.kinds.${row.kind}`, "home.kinds.other"]),
  trans: (row: Row): JSX.Element => (
    // refused: the key of Trans
    <Trans i18nKey={`home.kinds.${row.kind}`} />
  ),
  map: (row: Row): StatusKind | undefined =>
    // refused: a map
    KINDS[row.kind],
  lowerCaseMap: (row: Row): string | undefined =>
    // refused: a map in lower case
    words[row.kind],
  mapGiven: (glyphs: Readonly<Record<string, StatusKind>>, row: Row): StatusKind | undefined =>
    // refused: a map given to a helper
    glyphs[row.state],
  castKey: (row: Row): StatusKind | undefined =>
    // refused: a key with an assertion
    KINDS[row.state as AttentionKind],
  picked: (row: Row): StatusKind | undefined => {
    // refused: a computed name in a destructuring
    const { [row.kind]: glyph } = KINDS;
    return glyph;
  },
  negated: (row: Row): StatusKind | undefined =>
    // refused: a negated check
    !Object.hasOwn(KINDS, row.kind) ? KINDS[row.kind] : "other",
  otherBranch: (row: Row): StatusKind | undefined =>
    // refused: the branch where the check failed
    Object.hasOwn(KINDS, row.kind) ? "other" : KINDS[row.kind],
  either: (row: Row, admin: boolean): StatusKind | undefined =>
    // refused: a check that need not hold
    Object.hasOwn(KINDS, row.kind) || admin ? KINDS[row.kind] : "other",
  commented: (row: Row): StatusKind | undefined =>
    // refused: a check in a comment
    /* Object.hasOwn(KINDS, row.kind) ? */ KINDS[row.kind],
  quoted: (row: Row): string =>
    // refused: a check in a string
    `Object.hasOwn(KINDS, row.kind) ? ${String(KINDS[row.kind])}`,
  slashes: (row: Row): string =>
    // refused: a lookup after // in a string
    `see https: //example.com ${String(KINDS[row.kind])}`,
  otherMap: (row: Row): StatusKind | undefined =>
    // refused: a check of another map
    Object.hasOwn(words, row.kind) ? KINDS[row.kind] : "other",
  otherKey: (row: Row): StatusKind | undefined =>
    // refused: a check of another key
    Object.hasOwn(KINDS, row.state) ? KINDS[row.kind] : "other",
  late: (row: Row): StatusKind | undefined => {
    // refused: a check after the lookup
    const glyph = KINDS[row.kind];
    if (!Object.hasOwn(KINDS, row.kind)) return "other";
    return glyph;
  },
  notLeft: (t: TFunction, row: Row): string => {
    if (!Object.hasOwn(KINDS, row.kind)) t("home.unknown");
    // refused: a check that does not leave
    return t(`home.kinds.${row.kind}`);
  },
  notEqual: (t: TFunction, row: Row): string =>
    // refused: a value that is only not another
    row.kind !== "run_failed" ? t(`home.kinds.${row.kind}`) : "",
  changed: (t: TFunction, row: Row): string => {
    let kind = row.state;
    if (!Object.hasOwn(KINDS, kind)) return "";
    kind = row.kind;
    // refused: a variable that changed after its check
    return t(`home.kinds.${kind}`);
  },
  asserted: (row: Row): OwnKind =>
    // refused: a server value asserted to be the interface's own
    row.kind as OwnKind,
  annotated: (row: { readonly kind: "run_failed" | "table_late" } & Row): OwnKind => {
    // refused: a server value given to a variable of the interface's own type
    const kind: OwnKind = row.kind;
    return kind;
  },
  assigned: (row: { readonly kind: "run_failed" | "table_late" } & Row): OwnKind => {
    let kind: OwnKind = "run_failed";
    // refused: a server value assigned to a variable of the interface's own type
    kind = row.kind;
    return kind;
  },
  useStarted: (row: { readonly kind: "run_failed" | "table_late" } & Row): OwnKind => {
    // refused: a server value as the first value of a state of the interface's own type
    const [kind] = useState<OwnKind>(row.kind);
    return kind;
  },
  useSet: (row: { readonly kind: "run_failed" | "table_late" } & Row): (() => void) => {
    const [, setKind] = useState<OwnKind>("run_failed");
    return () => {
      // refused: a server value given to the setter of such a state
      setKind(row.kind);
    };
  },
  given: (say: (key: MessageKey) => string, row: Row): string =>
    // refused: a server value given to a parameter for a key
    say(row.state),
};
