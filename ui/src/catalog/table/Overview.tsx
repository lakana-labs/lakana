/**
 * The Overview tab: what a person wants to know about a table at a glance, on one screen.
 *
 * @packageDocumentation
 */
import { type JSX, useCallback, useState } from "react";
import { Button } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { getLineage, getTableHealth, type TableRef } from "../../api";
import { isModel } from "../../api/models";
import { modelPath } from "../../models/paths";
import { languageName } from "../../i18n/languageName";
import { useResource } from "../../shell/useResource";
import { VisibleText } from "../../shell/VisibleText";
import { tablePath } from "../paths";
import { ColumnsTable } from "./ColumnsTab";
import { ComesFrom } from "./ComesFrom";
import { Facts } from "./Facts";
import { HealthBlock } from "./HealthBlock";
import { wordFor } from "../../i18n/serverWord";
import { useTableData } from "./TableContext";
import { BackToGit, TextEditor, useDescribe, useReturnFocus } from "./TextEditor";

/** How many columns Overview shows before it links to all of them. */
const FIRST_COLUMNS = 5;

/**
 * The description with where it comes from, and the way to edit it and the table's label for
 * someone who may. Editing replaces the text with the editor; Back to the text from Git removes
 * an edit in the language shown. Focus returns to Edit, or to the heading when Edit is gone.
 *
 * @returns The block.
 */
function DescriptionBlock(): JSX.Element {
  const { t, i18n } = useTranslation();
  const { table, mayEdit } = useTableData();
  const { lang, labelLang, named, fallback, saveTable } = useDescribe(table);
  const [editing, setEditing] = useState(false);
  const { edit, fallback: heading, returned } = useReturnFocus<HTMLHeadingElement>();
  const edited = table.description_source === "edited" || table.label_source === "edited";
  const close = (): void => {
    setEditing(false);
    returned();
  };
  return (
    <section className="description flat-panel">
      <h2 className="block-heading" tabIndex={-1} ref={heading}>
        {t("table.description.heading")}
      </h2>
      {editing ? (
        <TextEditor
          texts={{ description: table.description, label: table.label }}
          lang={lang}
          labelLang={labelLang}
          named={named}
          onSave={saveTable}
          onDone={close}
        />
      ) : table.description === null ? (
        <p className="second">{t("table.description.none")}</p>
      ) : (
        <>
          <p className="description-text">
            <VisibleText text={table.description} />
          </p>
          {table.description_source !== null && (
            <p className="second">
              {wordFor(
                t,
                `table.description.source.${table.description_source}`,
                table.description_source,
              )}
            </p>
          )}
        </>
      )}
      {fallback && mayEdit && (
        <p className="second">
          {t("table.edit.fallback", { language: languageName(lang, i18n.language) })}
        </p>
      )}
      {edited && <p className="second">{t("table.edit.deployKeeps")}</p>}
      {mayEdit && !editing && (
        <div className="text-actions">
          <Button
            className="button"
            ref={edit}
            onPress={() => {
              setEditing(true);
            }}
          >
            {t("table.edit.button")}
          </Button>
          {edited && (
            <BackToGit
              name={null}
              reset={() =>
                saveTable({
                  ...(table.description_source === "edited" ? { description: null } : {}),
                  ...(table.label_source === "edited" ? { label: null } : {}),
                })
              }
              onDone={returned}
            />
          )}
        </div>
      )}
    </section>
  );
}

/**
 * Health in a sentence, read without the readers' names.
 *
 * @returns The block.
 */
function Health(): JSX.Element {
  const { ref, table } = useTableData();
  const { environment, namespace, name } = ref;
  const load = useCallback(
    () => getTableHealth({ environment, namespace, name }, { readers: false }),
    [environment, namespace, name],
  );
  return <HealthBlock summary={table.health_summary} resource={useResource(load)} />;
}

/**
 * The line that leads from a model's artifact page to its page in Models, where its versions,
 * pointers and drift are. It asks the models list (`isModel`), which answers 200 for a plain
 * artifact too and lists only models the person may read, so the read tells them nothing new; an
 * artifact that is no model, one in an environment they may not list, or any failure shows
 * nothing.
 *
 * @param props - The artifact.
 * @param props.place - The artifact.
 * @returns The line, or nothing.
 */
function ModelLine({ place }: { readonly place: TableRef }): JSX.Element | null {
  const { t } = useTranslation();
  const { environment, namespace, name } = place;
  const load = useCallback(
    () => isModel({ environment, namespace, name }),
    [environment, namespace, name],
  );
  const model = useResource(load);
  if (model.data !== true) {
    return null;
  }
  return (
    <p>
      {t("table.model.line")}{" "}
      <Link to={modelPath({ environment, namespace, name })}>{t("table.model.link")}</Link>
    </p>
  );
}

/**
 * Renders the description with where it comes from, the first five columns, health in a
 * sentence, the facts, and the tables directly upstream and downstream. Health is read without
 * the readers' names and lineage one step each way; nothing here runs a preview. A block whose
 * read fails says so on its own and leaves the rest as it is. An artifact has no columns and is
 * not judged, so it shows neither block and its health is never read.
 *
 * @returns The tab's content.
 */
export function Overview(): JSX.Element {
  const { t } = useTranslation();
  const { ref, table } = useTableData();
  const { environment, namespace, name } = ref;
  const node = `table:${table.uuid}`;
  const loadUp = useCallback(
    () => getLineage(environment, node, "upstream", 1),
    [environment, node],
  );
  const loadDown = useCallback(
    () => getLineage(environment, node, "downstream", 1),
    [environment, node],
  );
  const up = useResource(loadUp);
  const down = useResource(loadDown);
  return (
    <div className="overview">
      <div className="overview-main">
        {table.kind === "ARTIFACT" && <ModelLine place={ref} />}
        <DescriptionBlock />
        {table.schema.length > 0 && (
          <section className="first-columns flat-panel">
            <h2 className="block-heading">{t("table.columns.heading")}</h2>
            <ColumnsTable columns={table.schema.slice(0, FIRST_COLUMNS)} full={false} />
            <Link to={tablePath(environment, namespace, name, "columns")}>
              {t("table.columns.all")}
            </Link>
          </section>
        )}
        {table.kind !== "ARTIFACT" && <Health />}
      </div>
      <div className="overview-side">
        <Facts />
        <ComesFrom up={up} down={down} />
      </div>
    </div>
  );
}
