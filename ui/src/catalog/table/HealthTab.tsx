/**
 * The Health tab: every check with its latest result, each opening the check's history; every
 * signal with what it observed, and under it what the signals recorded lately; the last
 * maintenance; and who read the table in the last 7 days.
 * Its code loads only when the tab is opened.
 *
 * @remarks
 * Only an administrator asks for the readers' names (`readers=true`); the server records that
 * read in the audit log and refuses it with 503 when it cannot. Everyone else asks without them
 * and sees the count the table already carries.
 * @packageDocumentation
 */
import { type JSX, lazy, type ReactNode, Suspense, useCallback, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router";

import { ApiError, getTableHealth, type TableHealthOut, type TableRef } from "../../api";
import { personPath } from "../../access/personPath";
import { useMe } from "../../shell/me";
import { markedName, VisibleText } from "../../shell/VisibleText";
import { serverBusy } from "../../sign-in/messages";
import { wordFor } from "../../i18n/serverWord";
import { StatusGlyph } from "../../status/StatusGlyph";
import { statusOf } from "../../status/status";
import { When } from "../cells";
import { formatBytes } from "../format";
import { effectWord, firedLines, judged } from "./health";
import { OUTCOME_GLYPHS, wordOr } from "./healthWords";
import { useAddressDialog, useDialogLink } from "../../shell/addressDialog";
import { SignalState, SignalValueCells, SignalWhatCells } from "./signalCells";
import { SignalHistory } from "./SignalHistory";
import { TabBody } from "./TabBody";
import { type ListSortSpec, sortRows } from "../../shell/listSort";
import { SortHeader } from "../../shell/SortHeader";
import { useListSort } from "../../shell/useListSort";
import { useTableData } from "./TableContext";

type Check = TableHealthOut["checks"][number];
type Signal = TableHealthOut["signals"][number];

/** The columns the health checks sort by, in the browser. */
const CHECK_SORT: ListSortSpec<"name" | "result" | "failing" | "finished"> = {
  fields: { name: "asc", result: "asc", failing: "desc", finished: "desc" },
  natural: null,
  param: "checks",
};

/** The columns the health signals sort by, in the browser. */
const SIGNAL_SORT: ListSortSpec<"signal" | "column" | "state" | "effect" | "lastFired"> = {
  fields: { signal: "asc", column: "asc", state: "asc", effect: "asc", lastFired: "desc" },
  natural: null,
  param: "signals",
};

/** The columns the table's readers sort by, in the browser. */
const READER_SORT: ListSortSpec<"person" | "reads" | "lastRead"> = {
  fields: { person: "asc", reads: "desc", lastRead: "desc" },
  natural: null,
  param: "readers",
};

/** Properties of the tab's sections. */
interface HealthProps {
  /** The health the server answered. */
  readonly health: TableHealthOut;
}

/** A check's history, loaded when the address first opens one. */
const CheckHistoryDialog = lazy(() => import("./CheckHistoryDialog"));

/** The address's key that names the check whose history is open. */
const CHECK = "check";

/** A column's full profile, loaded when the address first opens one. */
const ProfileDialog = lazy(() => import("../profile/ProfileDialog"));

/** The address's key that names the column whose profile is open. */
const PROFILE = "profile";

/**
 * A check's name as the link that opens its history (`?check=<name>`), the other keys of the
 * address kept. A long name breaks between its parts in a narrow cell.
 *
 * @param props - The check.
 * @param props.name - The check's name.
 * @returns The link.
 */
function CheckLink({ name }: { readonly name: string }): JSX.Element {
  const link = useDialogLink(CHECK, name);
  return (
    <Link className="row-name" {...link}>
      <VisibleText text={name} breakable name />
    </Link>
  );
}

/**
 * The history of the check the address names (`?check=<name>`), for a check the table lists. It
 * closes as {@link useAddressDialog} says: back when the check's row opened it, else by dropping
 * the key, the focus then on the check's row.
 *
 * @param props - The health.
 * @param props.health - The health the server answered.
 * @returns The dialog, or nothing.
 */
function CheckFromAddress({ health }: HealthProps): JSX.Element | null {
  const { ref } = useTableData();
  const { asked, close } = useAddressDialog(CHECK);
  const name = health.checks.some((check) => check.name === asked) ? asked : null;
  if (name === null) {
    return null;
  }
  // A new check is a new dialog: nothing read for the last one stays.
  return (
    <Suspense fallback={null}>
      <CheckHistoryDialog key={name} table={ref} name={name} onClose={close} />
    </Suspense>
  );
}

/**
 * The link of a drift signal's row that opens its column's full profile (`?profile=<column>`),
 * the other keys of the address kept.
 *
 * @param props - The column.
 * @param props.column - The drifting column.
 * @returns The link.
 */
function ProfileLink({ column }: { readonly column: string }): JSX.Element {
  const { t } = useTranslation();
  const link = useDialogLink(PROFILE, column);
  return (
    <Link
      {...link}
      aria-label={t("table.healthTab.signals.showProfileOf", { column: markedName(column) })}
    >
      {t("table.healthTab.signals.showProfile")}
    </Link>
  );
}

/**
 * The full profile of the column the address names (`?profile=<column>`), for a column a drift
 * signal of the table watches: the profile of the snapshot it judged beside its reference, and
 * the profiled snapshots. It closes as {@link useAddressDialog} says.
 *
 * @param props - The health.
 * @param props.health - The health the server answered.
 * @returns The dialog, or nothing.
 */
function ProfileFromAddress({ health }: HealthProps): JSX.Element | null {
  const { ref } = useTableData();
  const { asked, close } = useAddressDialog(PROFILE);
  if (asked === null) {
    return null;
  }
  const signal = health.signals.find((each) => each.signal === "drift" && each.column === asked);
  if (signal === undefined) {
    return null;
  }
  const reference = signal.band?.reference_snapshot_id;
  // A new column is a new dialog: nothing read for the last one stays.
  return (
    <Suspense fallback={null}>
      <ProfileDialog
        key={asked}
        table={ref}
        column={asked}
        snapshot={signal.snapshot_id}
        reference={typeof reference === "string" ? reference : null}
        onClose={close}
      />
    </Suspense>
  );
}

/**
 * Every check with its result, failing rows and when it finished, each row opening the check's
 * history, and the count of reference checks hidden from the person.
 *
 * @param props - The health.
 * @param props.health - The health the server answered.
 * @returns The section.
 */
function Checks({ health }: HealthProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const sorting = useListSort(CHECK_SORT);
  const row = (check: Check): JSX.Element => {
    return (
      <tr key={check.name}>
        <td>
          <CheckLink name={check.name} />
        </td>
        <td>
          <span className="glyph-word">
            <StatusGlyph kind={statusOf(OUTCOME_GLYPHS, check.outcome)} />
            {wordOr(t, `table.healthTab.checks.outcome.${check.outcome}`, check.outcome)}
          </span>
          {check.error !== null && (
            <span className="second">
              <VisibleText text={check.error} />
            </span>
          )}
        </td>
        <td className="number">
          {check.failing_rows === null
            ? t("table.healthTab.checks.notCounted")
            : new Intl.NumberFormat(i18n.language).format(check.failing_rows)}
        </td>
        <td>
          <When iso={check.finished_at} never="" />
        </td>
        <td>
          <span className="chevron" aria-hidden="true">
            ›
          </span>
        </td>
      </tr>
    );
  };
  return (
    <section className="health-section flat-panel">
      <h2 className="block-heading">{t("table.healthTab.checks.heading")}</h2>
      {health.checks.length === 0 ? (
        <p className="second">{t("table.healthTab.checks.none")}</p>
      ) : (
        <div
          className="list-scroll checks-scroll"
          role="region"
          aria-label={t("table.healthTab.checks.region")}
          // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
          tabIndex={0}
        >
          <table className="list health-list">
            <thead>
              <tr>
                <SortHeader {...sorting.header("name")}>
                  {t("table.healthTab.checks.name")}
                </SortHeader>
                <SortHeader {...sorting.header("result")}>
                  {t("table.healthTab.checks.result")}
                </SortHeader>
                <SortHeader {...sorting.header("failing")} className="number">
                  {t("table.healthTab.checks.failingRows")}
                </SortHeader>
                <SortHeader {...sorting.header("finished")}>
                  {t("table.healthTab.checks.finished")}
                </SortHeader>
                <th scope="col">
                  <span className="visually-hidden">{t("list.open")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {sortRows(health.checks, sorting.sort, {
                name: (check) => check.name,
                result: (check) =>
                  wordFor(t, `table.healthTab.checks.outcome.${check.outcome}`, check.outcome),
                failing: (check) => check.failing_rows,
                finished: (check) => check.finished_at,
              }).map(row)}
            </tbody>
          </table>
        </div>
      )}
      {health.hidden_checks > 0 && (
        <p className="second">
          {t("table.healthTab.checks.hidden", { count: health.hidden_checks })}
        </p>
      )}
    </section>
  );
}

/**
 * One signal's row: what it watches, its state, what it observed against its usual band, its
 * effect and when it last fired. Values a mask or a filter hides stay hidden.
 *
 * @param props - The signal.
 * @param props.signal - The signal's current state.
 * @returns The row.
 */
function SignalRow({ signal }: { readonly signal: Signal }): JSX.Element {
  const { t } = useTranslation();
  return (
    <tr>
      <SignalWhatCells signal={signal} />
      <td>
        <SignalState signal={signal} />
      </td>
      <SignalValueCells signal={signal} />
      <td className="one-line">
        {effectWord(signal.effect, t) ?? <VisibleText text={signal.effect} />}
      </td>
      <td className="one-line">
        <When iso={signal.last_fired_at ?? null} never={t("table.healthTab.signals.neverFired")} />
      </td>
      <td className="one-line">
        {signal.signal === "drift" && signal.column !== null && (
          <ProfileLink column={signal.column} />
        )}
      </td>
    </tr>
  );
}

/**
 * Every signal in a region that scrolls on its own, and under it the sentence of each one that
 * fired, as the Overview words it.
 *
 * @param props - The health.
 * @param props.health - The health the server answered.
 * @returns The section.
 */
function Signals({ health }: HealthProps): JSX.Element {
  const { t } = useTranslation();
  const lines = firedLines({ ...health, checks: [] }, t);
  const sorting = useListSort(SIGNAL_SORT);
  // What a signal observed and its usual band are measures of different kinds (rows, a share,
  // a time), with no order across signals: they do not sort.
  const columns = ["signal", "column", "state", "observed", "band", "effect", "lastFired"] as const;
  return (
    <section className="health-section flat-panel">
      <h2 className="block-heading">{t("table.healthTab.signals.heading")}</h2>
      {health.signals.length === 0 ? (
        <p className="second">{t("table.healthTab.signals.none")}</p>
      ) : (
        <>
          <div
            className="list-scroll signals-scroll"
            role="region"
            aria-label={t("table.healthTab.signals.region")}
            // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            tabIndex={0}
          >
            <table className="list list-static health-list">
              <thead>
                <tr>
                  {columns.map((column) =>
                    column === "observed" || column === "band" ? (
                      <th key={column} scope="col">
                        {t(`table.healthTab.signals.${column}`)}
                      </th>
                    ) : (
                      <SortHeader key={column} {...sorting.header(column)}>
                        {t(`table.healthTab.signals.${column}`)}
                      </SortHeader>
                    ),
                  )}
                  <th scope="col">
                    <span className="visually-hidden">{t("table.healthTab.signals.profile")}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {sortRows(health.signals, sorting.sort, {
                  signal: (signal) =>
                    wordFor(t, `table.healthTab.signals.names.${signal.signal}`, signal.signal),
                  // The whole table sorts before its columns.
                  column: (signal) => signal.column ?? "",
                  state: (signal) =>
                    wordFor(t, `table.healthTab.signals.states.${signal.state}`, signal.state),
                  effect: (signal) => effectWord(signal.effect, t) ?? signal.effect,
                  lastFired: (signal) => signal.last_fired_at ?? null,
                }).map((signal) => (
                  <SignalRow key={signal.id} signal={signal} />
                ))}
              </tbody>
            </table>
          </div>
          {lines.length > 0 && (
            <ul className="health-lines">
              {lines.map((line, index) => (
                <li key={String(index)}>
                  <StatusGlyph kind={line.severity === "failing" ? "failed" : "warning"} />
                  <span>
                    <VisibleText text={line.sentence} />
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}

/** Properties of {@link Fact}. */
interface FactProps {
  /** Its name in words. */
  readonly term: string;
  /** What it is. */
  readonly children: ReactNode;
}

/**
 * One fact of the last maintenance or compaction.
 *
 * @param props - The fact.
 * @param props.term - Its name in words.
 * @param props.children - What it is.
 * @returns The pair.
 */
function Fact({ term, children }: FactProps): JSX.Element {
  return (
    <div className="fact">
      <dt>{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/**
 * The last maintenance that changed the table: when, whether it completed, and what it removed.
 *
 * @param props - The health.
 * @param props.health - The health the server answered.
 * @returns The section.
 */
function Maintenance({ health }: HealthProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const last = health.last_maintenance;
  return (
    <section className="health-section flat-panel">
      <h2 className="block-heading">{t("table.healthTab.maintenance.heading")}</h2>
      {last === null ? (
        <p className="second">{t("table.healthTab.maintenance.none")}</p>
      ) : (
        <dl className="maintenance">
          <Fact term={t("table.healthTab.maintenance.finished")}>
            <When iso={last.finished_at} never="" />
          </Fact>
          <Fact term={t("table.healthTab.maintenance.status")}>
            {wordFor(t, `table.healthTab.maintenance.statuses.${last.status}`, last.status)}
          </Fact>
          <Fact term={t("table.healthTab.maintenance.snapshots")}>
            {String(last.snapshots_expired)}
          </Fact>
          <Fact term={t("table.healthTab.maintenance.files")}>
            {t("table.healthTab.maintenance.filesSize", {
              count: last.files_deleted,
              size: formatBytes(last.bytes_deleted, i18n.language),
            })}
          </Fact>
          <Fact term={t("table.healthTab.maintenance.tags")}>{String(last.tags_removed)}</Fact>
        </dl>
      )}
    </section>
  );
}

/**
 * The last compaction of the table: when, how it ended, and how many small files became how many.
 * One that merged nothing is shown too, with the server's reason if it gave one.
 *
 * @param props - The health.
 * @param props.health - The health the server answered.
 * @returns The section.
 */
function Compaction({ health }: HealthProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const last = health.last_compaction;
  return (
    <section className="health-section flat-panel">
      <h2 className="block-heading">{t("table.healthTab.compaction.heading")}</h2>
      {last === null ? (
        <p className="second">{t("table.healthTab.compaction.none")}</p>
      ) : (
        <dl className="maintenance">
          <Fact term={t("table.healthTab.compaction.finished")}>
            <When iso={last.finished_at} never="" />
          </Fact>
          <Fact term={t("table.healthTab.compaction.status")}>
            {wordFor(t, `table.healthTab.compaction.statuses.${last.status}`, last.status)}
          </Fact>
          <Fact term={t("table.healthTab.compaction.files")}>
            {last.files_before === 0
              ? t("table.healthTab.compaction.filesNone")
              : t("table.healthTab.compaction.filesMerged", {
                  count: last.files_before,
                  after: last.files_after,
                })}
          </Fact>
          {last.files_before > 0 && (
            <Fact term={t("table.healthTab.compaction.size")}>
              {t("table.healthTab.compaction.sizeChange", {
                before: formatBytes(last.bytes_before, i18n.language),
                after: formatBytes(last.bytes_after, i18n.language),
              })}
            </Fact>
          )}
          {last.note !== null && (
            <Fact term={t("table.healthTab.compaction.note")}>
              <VisibleText text={last.note} />
            </Fact>
          )}
        </dl>
      )}
    </section>
  );
}

/**
 * Who read the table in the last 7 days. An administrator sees each name, linked to the person,
 * with the reads and the last read; everyone else, and an administrator the server sent no
 * names, sees only how many people read it. When the names were refused because the read could
 * not be recorded, a line says so with the next step. Opened at `#readers`, the heading takes the
 * focus.
 *
 * @param props - The health and whether the names were refused.
 * @param props.health - The health the server answered.
 * @param props.refused - Whether the names were refused because the read could not be audited.
 * @returns The section.
 */
function Readers({ health, refused }: HealthProps & { readonly refused: boolean }): JSX.Element {
  const { t } = useTranslation();
  const me = useMe();
  const { table } = useTableData();
  const { hash } = useLocation();
  const heading = useRef<HTMLHeadingElement>(null);
  const sorting = useListSort(READER_SORT);
  useEffect(() => {
    if (hash === "#readers") {
      heading.current?.focus();
    }
  }, [hash]);
  // Only an administrator asked for the names; whatever else arrives is not shown.
  const readers = me.admin ? health.readers : null;
  let shown: ReactNode;
  if (readers === null) {
    shown = (
      <>
        {refused && <p role="status">{t("table.healthTab.readers.unavailable")}</p>}
        <p>{t("table.healthTab.readers.count", { count: table.readers_7d })}</p>
      </>
    );
  } else if (readers.length === 0) {
    shown = <p className="second">{t("table.healthTab.readers.none")}</p>;
  } else {
    shown = (
      <>
        <table className="list list-static">
          <thead>
            <tr>
              <SortHeader {...sorting.header("person")}>
                {t("table.healthTab.readers.person")}
              </SortHeader>
              <SortHeader {...sorting.header("reads")} className="number">
                {t("table.healthTab.readers.reads")}
              </SortHeader>
              <SortHeader {...sorting.header("lastRead")}>
                {t("table.healthTab.readers.lastRead")}
              </SortHeader>
            </tr>
          </thead>
          <tbody>
            {sortRows(readers, sorting.sort, {
              person: (reader) => reader.principal,
              reads: (reader) => reader.read_count,
              lastRead: (reader) => reader.last_read_at,
            }).map((reader) => (
              <tr key={reader.principal}>
                <td>
                  <Link to={personPath(reader.principal)}>
                    <VisibleText text={reader.principal} />
                  </Link>
                </td>
                <td className="number">
                  {t("table.healthTab.readers.readCount", { count: reader.read_count })}
                </td>
                <td>
                  <When iso={reader.last_read_at} never="" />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="second">{t("table.healthTab.readers.audited")}</p>
      </>
    );
  }
  return (
    <section className="health-section flat-panel" id="readers">
      <h2 className="block-heading" tabIndex={-1} ref={heading}>
        {t("table.healthTab.readers.heading")}
      </h2>
      {shown}
    </section>
  );
}

/** What the tab read: the health, and whether the readers' names were refused. */
interface HealthRead {
  /** The health the server answered. */
  readonly health: TableHealthOut;
  /** Whether an administrator's read with the names was refused because it could not be audited. */
  readonly readersRefused: boolean;
}

/**
 * Reads the health: for an administrator with the readers' names, and when the server cannot
 * record that read (503) once more without them, so checks and signals still show; for everyone
 * else without them.
 *
 * @param ref - The table.
 * @param admin - Whether the person is an administrator.
 * @returns The health, and whether the names were refused.
 * @throws {ApiError} for any other refusal, and when the server is busy.
 */
async function readHealth(ref: TableRef, admin: boolean): Promise<HealthRead> {
  if (admin) {
    try {
      return { health: await getTableHealth(ref, { readers: true }), readersRefused: false };
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 503) || serverBusy(error)) {
        throw error;
      }
    }
  }
  return { health: await getTableHealth(ref, { readers: false }), readersRefused: admin };
}

/**
 * The Health tab. It reads the health with the readers' names for an administrator and without
 * them for everyone else. A failed read, the audit's 503 included, says why with Try again; the
 * focus then goes to the tab, because the button is gone.
 *
 * @returns The tab's content.
 */
export default function HealthTab(): JSX.Element {
  const { t } = useTranslation();
  const me = useMe();
  const { ref } = useTableData();
  const { environment, namespace, name } = ref;
  const load = useCallback(
    () => readHealth({ environment, namespace, name }, me.admin),
    [environment, namespace, name, me.admin],
  );
  return (
    <TabBody className="health-tab" load={load} reading={t("table.healthTab.reading")}>
      {({ health, readersRefused }) => (
        <>
          {!judged(health) && <p>{t("table.healthTab.notJudged")}</p>}
          <Checks health={health} />
          <CheckFromAddress health={health} />
          <Signals health={health} />
          <ProfileFromAddress health={health} />
          <SignalHistory />
          <Maintenance health={health} />
          <Compaction health={health} />
          <Readers health={health} refused={readersRefused} />
        </>
      )}
    </TabBody>
  );
}
