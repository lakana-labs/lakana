/**
 * The columns of a table as a table: on the Columns tab all of them with every fact, on Overview
 * the first few.
 *
 * @packageDocumentation
 */
import { type JSX, lazy, Suspense, useEffect, useRef, useState } from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";

import type { ColumnOut, ModelReferenceOut, TableOut } from "../../api";
import { markedName, VisibleText } from "../../shell/VisibleText";
import { Unknown } from "../cells";
import { TermLinks } from "../glossary/TermLinks";
import { splitDotted, tablePath } from "../paths";
import { languageName } from "../../i18n/languageName";
import { editLanguage } from "./language";
import { useAddressDialog, useDialogLink } from "../../shell/addressDialog";
import { useTableData } from "./TableContext";
import { type ListSortSpec, sortRows } from "../../shell/listSort";
import { SortHeader } from "../../shell/SortHeader";
import { useListSort } from "../../shell/useListSort";
import { BackToGit, TextEditor, useDescribe, useReturnFocus } from "./TextEditor";

/**
 * What a column is in the table's model: part of its key, or a measure.
 *
 * @param table - The table.
 * @param column - The column's name.
 * @returns `key` for a key column (also when it is a measure), `measure`, or null.
 */
export function columnRole(table: TableOut, column: string): "key" | "measure" | null {
  if (table.model?.key.includes(column) === true) {
    return "key";
  }
  return table.model?.measures.some((measure) => measure.column === column) === true
    ? "measure"
    : null;
}

/**
 * The references the table's header declares for a column.
 *
 * @param table - The table.
 * @param column - The column's name.
 * @returns The references whose referencing column it is; none for a table without a model.
 */
export function columnJoins(table: TableOut, column: string): readonly ModelReferenceOut[] {
  return table.model?.references.filter((reference) => reference.column === column) ?? [];
}

// What uses a column reads and shows the impact list, which most visits to the tab never open.
const UsedByDialog = lazy(() => import("./UsedByDialog"));

/** The number of cells in a row of the full table that can be edited. */
const COLUMNS_WITH_ACTIONS = 9;

/** The address's key that names the column whose Used by dialog is open. */
const USED_BY = "usedBy";

/** The address's key that names the column a link to it marks (a search hit's, #832). */
const COLUMN = "column";

/**
 * "Used by ›" for a column: a link to the same address with the column's Used by dialog open.
 * It carries no number: what uses a column is read only when the dialog opens.
 *
 * @param props - The column.
 * @param props.name - The column's name.
 * @returns The link.
 */
function UsedByLink({ name }: { readonly name: string }): JSX.Element {
  const { t } = useTranslation();
  const link = useDialogLink(USED_BY, name);
  return (
    <Link {...link} aria-label={t("table.columns.usedByFor", { column: markedName(name) })}>
      {t("table.columns.usedBy")}
      <span className="used-by-mark" aria-hidden="true">
        {" ›"}
      </span>
    </Link>
  );
}

/** The columns of the Columns tab's list that sort. */
type ColumnField = "name" | "type" | "nulls" | "role" | "joins" | "terms";

/** How the Columns tab sorts, in the browser; without a sort, the table's own column order. */
const COLUMN_SORT: ListSortSpec<ColumnField> = {
  fields: { name: "asc", type: "asc", nulls: "asc", role: "asc", joins: "asc", terms: "asc" },
  natural: null,
};

/** Properties of {@link ColumnsTable}. */
export interface ColumnsTableProps {
  /** The columns to show, in order. */
  readonly columns: readonly ColumnOut[];
  /** Whether to show nullability, joins and terms too; Overview shows name, type and text. */
  readonly full: boolean;
}

/**
 * One reference as a link to the table it points at, or as plain text when that table does not
 * exist or its name cannot be split into a namespace and a name.
 *
 * @param props - The reference.
 * @param props.join - The reference.
 * @returns The link or the text.
 */
function Join({ join }: { readonly join: ModelReferenceOut }): JSX.Element {
  const { t } = useTranslation();
  const { ref } = useTableData();
  const place = join.target_exists ? splitDotted(join.target) : null;
  const text = `${join.target}.${join.target_column}`;
  return (
    <span className="column-join">
      <span className="visually-hidden">{t("table.columns.joinsTo")} </span>
      <span aria-hidden="true">→</span>{" "}
      {place === null ? (
        <VisibleText text={text} />
      ) : (
        <Link to={tablePath(ref.environment, place.namespace, place.name)}>
          <VisibleText text={text} />
        </Link>
      )}
    </span>
  );
}

/** Properties of {@link ColumnRow}. */
interface ColumnRowProps {
  /** The column. */
  readonly column: ColumnOut;
  /** Whether to show nullability, joins, terms and the way to edit. */
  readonly full: boolean;
  /** Whether the address names this column: it is marked, scrolled to and focused. */
  readonly current: boolean;
  /** Whether this column's editor is open. */
  readonly editing: boolean;
  /** Whether another column's editor is open: Edit waits until it is saved or cancelled. */
  readonly blocked: boolean;
  /** Opens or closes this column's editor. */
  readonly onEditing: (editing: boolean) => void;
}

/**
 * One column: its facts, and under it, while it is being edited, the editor of its label and
 * description. Focus returns to the column's Edit, or to the row when Edit is gone.
 *
 * @param props - The column and whether it is being edited.
 * @param props.column - The column.
 * @param props.full - Whether to show every fact and the way to edit.
 * @param props.current - Whether the address names this column.
 * @param props.editing - Whether the editor is open.
 * @param props.blocked - Whether another column's editor is open.
 * @param props.onEditing - Opens or closes the editor.
 * @returns The row, and the editor's row while it is open.
 */
function ColumnRow({
  column,
  full,
  current,
  editing,
  blocked,
  onEditing,
}: ColumnRowProps): JSX.Element {
  const { t } = useTranslation();
  const { ref, table, mayEdit } = useTableData();
  const { lang, labelLang, named, saveColumn } = useDescribe(column);
  const { edit, fallback: row, returned } = useReturnFocus<HTMLTableRowElement>();
  const role = columnRole(table, column.name);
  const roleWord = role === null ? null : t(`table.columns.roles.${role}`);
  const editable = full && mayEdit;
  const edited = column.description_source === "edited" || column.label_source === "edited";
  const close = (): void => {
    onEditing(false);
    returned();
  };
  // An ordinary effect, so it runs after the shell's move to the page's heading and wins it: the
  // column's row comes to the middle of its region, and its name takes the focus once.
  const name = useRef<HTMLTableCellElement>(null);
  useEffect(() => {
    if (current) {
      row.current?.scrollIntoView({ block: "center" });
      name.current?.focus({ preventScroll: true });
    }
  }, [current, row]);
  return (
    <>
      <tr tabIndex={-1} ref={row} aria-current={current ? "true" : undefined}>
        <td className="column-name" tabIndex={-1} ref={name}>
          <VisibleText text={column.name} name />
          {column.label !== null && (
            <span className="second column-label">
              <VisibleText text={column.label} />
            </span>
          )}
        </td>
        <td>
          <code className="column-type">
            <VisibleText text={column.type} />
          </code>
          {!full && roleWord !== null && <span className="second">{roleWord}</span>}
        </td>
        {full && (
          <td>{column.nullable ? t("table.columns.nullable") : t("table.columns.required")}</td>
        )}
        {full && <td>{roleWord}</td>}
        {full && (
          <td>
            {columnJoins(table, column.name).map((join) => (
              <Join key={join.id} join={join} />
            ))}
          </td>
        )}
        <td className="column-description">
          {column.description === null ? (
            <Unknown words={t("table.columns.noDescription")} />
          ) : (
            <VisibleText text={column.description} />
          )}
        </td>
        {full && (
          <td>
            <TermLinks environment={ref.environment} terms={column.terms} />
          </td>
        )}
        {full && (
          <td className="column-used-by">
            <UsedByLink name={column.name} />
          </td>
        )}
        {editable && (
          <td className="column-actions">
            {!editing && (
              <Button
                className="button"
                ref={edit}
                isDisabled={blocked}
                aria-label={t(blocked ? "table.edit.buttonBlocked" : "table.edit.buttonFor", {
                  name: column.name,
                })}
                onPress={() => {
                  onEditing(true);
                }}
              >
                {t("table.edit.button")}
              </Button>
            )}
            {!editing && edited && (
              <BackToGit
                name={markedName(column.name)}
                reset={() =>
                  saveColumn(column.name, {
                    ...(column.description_source === "edited" ? { description: null } : {}),
                    ...(column.label_source === "edited" ? { label: null } : {}),
                  })
                }
                onDone={returned}
              />
            )}
          </td>
        )}
      </tr>
      {full && editing && (
        <tr className="text-editor-row">
          <td colSpan={COLUMNS_WITH_ACTIONS}>
            <TextEditor
              texts={{ description: column.description, label: column.label }}
              lang={lang}
              labelLang={labelLang}
              named={named}
              onSave={(change) => saveColumn(column.name, change)}
              onDone={close}
            />
          </td>
        </tr>
      )}
    </>
  );
}

/**
 * Renders the columns as a table. The facts a reader needs to join and read the table are
 * there; a glossary term opens its page.
 *
 * @param props - The columns and whether to show every fact.
 * @param props.columns - The columns.
 * @param props.full - Whether to show nullability, joins and terms.
 * @returns The table.
 */
export function ColumnsTable({ columns, full }: ColumnsTableProps): JSX.Element {
  const { t } = useTranslation();
  const { table, mayEdit } = useTableData();
  const [editing, setEditing] = useState<string | null>(null);
  const [params] = useSearchParams();
  const asked = params.get(COLUMN);
  // Overview's first columns keep the table's own order: it is a glimpse, Columns sorts.
  const sorting = useListSort(COLUMN_SORT);
  const sort = full ? sorting.sort : { field: null, order: "asc" as const };
  const head = (field: ColumnField, words: string): JSX.Element =>
    full ? (
      <SortHeader {...sorting.header(field)}>{words}</SortHeader>
    ) : (
      <th scope="col">{words}</th>
    );
  return (
    <table className="list columns-table">
      <thead>
        <tr>
          {head("name", t("table.columns.name"))}
          {head("type", t("table.columns.type"))}
          {full && head("nulls", t("table.columns.nulls"))}
          {full && head("role", t("table.columns.role"))}
          {full && head("joins", t("table.columns.joins"))}
          {/* A description is free text, with no order that means something. */}
          <th scope="col">{t("table.columns.description")}</th>
          {full && head("terms", t("table.columns.terms"))}
          {/* What uses a column is read only when its dialog opens, so it does not sort. */}
          {full && (
            <th scope="col">
              <span className="visually-hidden">{t("table.columns.usedByHead")}</span>
            </th>
          )}
          {full && mayEdit && (
            <th scope="col">
              <span className="visually-hidden">{t("table.columns.actions")}</span>
            </th>
          )}
        </tr>
      </thead>
      <tbody>
        {sortRows(columns, sort, {
          name: (column) => column.name,
          type: (column) => column.type,
          // Required first going up.
          nulls: (column) => (column.nullable ? 1 : 0),
          role: (column) => {
            const role = columnRole(table, column.name);
            return role === null ? null : t(`table.columns.roles.${role}`);
          },
          joins: (column) => {
            const join = columnJoins(table, column.name)[0];
            return join === undefined ? null : `${join.target}.${join.target_column}`;
          },
          terms: (column) =>
            column.terms.length === 0 ? null : column.terms.map((term) => term.name).join(", "),
        }).map((column) => (
          <ColumnRow
            key={column.name}
            column={column}
            full={full}
            current={asked === column.name}
            editing={editing === column.name}
            blocked={editing !== null && editing !== column.name}
            onEditing={(open) => {
              setEditing(open ? column.name : null);
            }}
          />
        ))}
      </tbody>
    </table>
  );
}

/**
 * What a person who may edit should know before they do: that a deploy keeps an edited text, and
 * that a page with no text in their language shows and edits the main language.
 *
 * @returns The notes, or nothing for someone who may not edit.
 */
function ColumnNotes(): JSX.Element | null {
  const { t, i18n } = useTranslation();
  const { table, mayEdit } = useTableData();
  const { lang, fallback } = editLanguage(table, { description_language: null });
  if (!mayEdit) {
    return null;
  }
  const edited = table.schema.some(
    (column) => column.description_source === "edited" || column.label_source === "edited",
  );
  return (
    <>
      {fallback && (
        <p className="second">
          {t("table.edit.fallback", { language: languageName(lang, i18n.language) })}
        </p>
      )}
      {edited && <p className="second">{t("table.edit.deployKeeps")}</p>}
    </>
  );
}

/**
 * The Used by dialog the address names (`?usedBy=<column>`), for a column the table has. It
 * closes as {@link useAddressDialog} says: back when a Used by link opened it, else by dropping
 * the key, the focus then on the column's Used by link.
 *
 * @returns The dialog, or nothing.
 */
function UsedByFromAddress(): JSX.Element | null {
  const { table } = useTableData();
  const { asked, close } = useAddressDialog(USED_BY);
  const column = table.schema.some((each) => each.name === asked) ? asked : null;
  if (column === null) {
    return null;
  }
  return (
    <Suspense fallback={null}>
      {/* A new column is a new dialog: nothing read for the last one stays. */}
      <UsedByDialog key={column} column={column} onClose={close} />
    </Suspense>
  );
}

/**
 * The Columns tab: every column in a region that scrolls on its own, so a wide schema never
 * makes the page scroll sideways, and the Used by dialog the address names.
 *
 * @returns The tab's content.
 */
export function ColumnsTab(): JSX.Element {
  const { t } = useTranslation();
  const { table } = useTableData();
  const [params] = useSearchParams();
  const asked = params.get(COLUMN);
  if (table.schema.length === 0) {
    return <p className="empty">{t("table.columns.none")}</p>;
  }
  return (
    <>
      <ColumnNotes />
      {asked !== null && !table.schema.some((column) => column.name === asked) && (
        <p className="second">{t("table.columns.notAColumn", { column: markedName(asked) })}</p>
      )}
      <div
        className="list-scroll"
        role="region"
        aria-label={t("table.columns.region")}
        // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
      >
        <ColumnsTable columns={table.schema} full />
      </div>
      <UsedByFromAddress />
    </>
  );
}
