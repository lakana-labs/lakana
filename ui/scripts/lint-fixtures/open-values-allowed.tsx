/**
 * No violation of `lakana/open-values`, for `open-values.test.ts`: lookups by the interface's own
 * values, and by a server value behind a check. The lint run ignores this directory; the test lints
 * it on purpose.
 *
 * @packageDocumentation
 */
import i18next, { type TFunction } from "i18next";
import { type JSX, useState } from "react";
import { Trans } from "react-i18next";

import type { AttentionKind } from "../../src/api";
import type { MessageKey } from "../../src/i18n/messageKey";
import { wordFor } from "../../src/i18n/serverWord";
import { statusOf, type StatusKind } from "../../src/status/status";

/** What the server sent. */
interface Row {
  readonly kind: AttentionKind;
  readonly state: string;
}

/** A tab, declared by the interface. */
type Tab = "overview" | "access";

const P = "settings.page";
const TABS: readonly Tab[] = ["overview", "access"];
const STEPS = ["first", "second"] as const;
const ROWS = [
  ["docs", "help.docs"],
  ["tour", "help.tour"],
] as const;
const KINDS: Readonly<Record<string, StatusKind>> = { run_failed: "failed" };
const TITLES = { overview: "tabs.overview", access: "tabs.access" };

/**
 * Whether the interface knows a kind.
 *
 * @param kind - The kind.
 * @returns Whether it does.
 */
function isKnown(kind: string): boolean {
  return Object.keys(KINDS).includes(kind);
}

export const ALLOWED = {
  constant: (t: TFunction): string => t(`${P}.title`),
  prop: (t: TFunction, tab: Tab): string => t(`tabs.${tab}`),
  field: (t: TFunction, { tab }: { readonly tab: Tab }): string => t(`tabs.${tab}`),
  each: (t: TFunction): string[] => TABS.map((tab) => t(`tabs.${tab}`)),
  steps: (t: TFunction): string[] => STEPS.map((step) => t("steps." + step)),
  columns: (t: TFunction): string[] => ROWS.map(([, name]) => t(name)),
  choice: (t: TFunction, more: boolean): string => t(`list.${more ? "first" : "all"}`),
  passedOn: (t: TFunction, key: MessageKey): string => t(`${key}.title`),
  ownMap: (t: TFunction, tab: Tab): string => t(TITLES[tab]),
  trans: (tab: Tab): JSX.Element => <Trans i18nKey={`tabs.${tab}`} />,
  position: (rows: readonly Row[], index: number): Row | undefined => rows[index],
  data: (cells: Readonly<Record<string, string>>, row: Row): string | undefined => cells[row.state],
  worded: (t: TFunction, row: Row): string => wordFor(t, `kinds.${row.kind}`, row.kind),
  hasOwn: (row: Row): StatusKind | undefined =>
    Object.hasOwn(KINDS, row.kind) ? KINDS[row.kind] : "other",
  and: (row: Row, admin: boolean): StatusKind | undefined | false =>
    admin && Object.hasOwn(KINDS, row.kind) && KINDS[row.kind],
  left: (t: TFunction, row: Row): string => {
    if (!Object.hasOwn(KINDS, row.kind)) return row.kind;
    return t(`kinds.${row.kind}`);
  },
  named: (t: TFunction, row: Row): string => {
    const known = Object.hasOwn(KINDS, row.kind);
    return known ? t(`kinds.${row.kind}`) : row.kind;
  },
  listed: (t: TFunction, row: Row): string =>
    (STEPS as readonly string[]).includes(row.state) ? t(`steps.${row.state}`) : row.state,
  helper: (t: TFunction, row: Row): string =>
    isKnown(row.state) ? t(`kinds.${row.state}`) : row.state,
  exists: (t: TFunction, row: Row): string => {
    const key = `kinds.${row.kind}`;
    return i18next.exists(key) ? t(key) : row.kind;
  },
  status: (t: TFunction, row: Row): string => {
    const state = statusOf(KINDS, row.kind);
    return state === "other" ? row.kind : t(`kinds.${row.kind}`);
  },
  useOwnState: (tab: Tab): (() => void) => {
    let next: Tab = "overview";
    next = tab;
    const [current, setTab] = useState<Tab>(next);
    const [, setLast] = useState<Tab | null>(null);
    return () => {
      setLast(current);
      setTab(tab);
    };
  },
  equal: (t: TFunction, row: Row): string =>
    row.kind === "run_failed" ? t(`kinds.${row.kind}`) : row.kind,
};
