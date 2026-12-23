/**
 * The Models list: the models of one environment the person may read, each with its champion and
 * challenger, how it drifts, how many versions it has, its format and when it was last trained.
 *
 * @packageDocumentation
 */
import "./models.css";

import { type JSX, useCallback, useEffect } from "react";
import { Input, Label, SearchField } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";

import { getTableTree } from "../api";
import { type EnvironmentChoice, listEnvironments } from "../api/environments";
import { listModels, MAX_Q, type ModelOut } from "../api/models";
import { openFromCell, Unknown, When } from "../catalog/cells";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { useCursorPages } from "../catalog/views/useCursorPages";
import { ViewList } from "../catalog/views/ViewList";
import { ChoiceMenu } from "../shell/ChoiceMenu";
import { EnvironmentPicker } from "../shell/EnvironmentPicker";
import { Page } from "../shell/Page";
import { useTypedText } from "../shell/useTypedText";
import { useResource } from "../shell/useResource";
import { markedText, VisibleText } from "../shell/VisibleText";
import { modelPath, modelsPath } from "./paths";
import { DriftState, FormatWord, RunsCodePill } from "./words";
import "./modelStrings";

/** How long typing must pause before the list is read again. */
const SEARCH_PAUSE_MS = 250;

/** The namespace picker's choice for every namespace; a namespace's own choice is `ns:<path>`. */
const ALL_NAMESPACES = "all";

/** What the list reads before its rows: the environments and the namespaces of each. */
interface Places {
  /** The environments the person may read, as the server lists them. */
  readonly environments: readonly EnvironmentChoice[];
  /** The dotted namespaces of each environment that hold something the person may read. */
  readonly namespaces: ReadonlyMap<string, readonly string[]>;
}

/**
 * Reads the environments the person may read and the namespaces of each.
 *
 * @returns The places.
 */
async function readPlaces(): Promise<Places> {
  const [environments, tree] = await Promise.all([listEnvironments(), getTableTree()]);
  return {
    environments,
    namespaces: new Map(
      tree.environments.map((environment) => [
        environment.name,
        environment.namespaces.map((namespace) => namespace.path),
      ]),
    ),
  };
}

/** Properties of {@link ModelRows}. */
interface ModelRowsProps {
  /** The environments the person may read. */
  readonly environments: readonly EnvironmentChoice[];
  /** The namespaces of the chosen environment. */
  readonly namespaces: readonly string[];
  /** The chosen environment. */
  readonly environment: string;
  /** The chosen namespace; empty for all. */
  readonly namespace: string;
  /** The text searched for, as the address holds it. */
  readonly q: string;
  /** Sets the address's filter; typing replaces the address's entry, a choice adds one. */
  readonly onFilter: (filter: ModelsFilter, replace?: boolean) => void;
}

/** The filter of the list, as the address holds it. */
interface ModelsFilter {
  /** The environment. */
  readonly environment: string;
  /** The dotted namespace; empty for all. */
  readonly namespace: string;
  /** The text searched for; empty for none. */
  readonly q: string;
}

/**
 * One model's row: its name opens it, and every other cell says its state in words.
 *
 * @param props - The model and its environment.
 * @param props.model - The model.
 * @param props.environment - Its environment.
 * @returns The row.
 */
function ModelRow({
  model,
  environment,
}: {
  readonly model: ModelOut;
  readonly environment: string;
}): JSX.Element {
  const { t } = useTranslation();
  const ref = { environment, namespace: model.namespace, name: model.name };
  const pointer = (name: string): JSX.Element => {
    const version = Object.hasOwn(model.pointers, name) ? model.pointers[name] : undefined;
    return version === undefined ? (
      <Unknown words={t("models.list.noPointer")} />
    ) : (
      <>{String(version)}</>
    );
  };
  return (
    // Cells with hover text sit above the row's link overlay so the pointer reaches them; a plain
    // click on one is handed to the link. The keyboard has the link.
    <tr onClick={openFromCell}>
      <td>
        <Link className="row-name" to={modelPath(ref)}>
          <VisibleText text={`${model.namespace}.${model.name}`} name />
        </Link>
      </td>
      <td className="number">{pointer("champion")}</td>
      <td className="number">{pointer("challenger")}</td>
      <td>
        <DriftState summary={model.drift} />
      </td>
      <td className="number">{model.versions}</td>
      <td>
        <span className="models-format">
          {model.latest_format === null ? (
            <Unknown words={t("models.list.noFormat")} />
          ) : (
            <FormatWord format={model.latest_format} />
          )}
          {model.runs_code_versions > 0 && <RunsCodePill />}
        </span>
      </td>
      <td className="one-line">
        <When iso={model.trained_at ?? null} never={t("models.list.neverTrained")} />
      </td>
      <td>
        <span className="chevron" aria-hidden="true">
          ›
        </span>
      </td>
    </tr>
  );
}

/**
 * The toolbar and the table of one environment: the search and the namespace live in the
 * address, and a new one reads the list again from its first page, as a cursor belongs to the
 * filter it was read with.
 *
 * @param props - The places, the filter and the way to change it.
 * @param props.environments - The environments the person may read.
 * @param props.namespaces - The namespaces of the chosen environment.
 * @param props.environment - The chosen environment.
 * @param props.namespace - The chosen namespace.
 * @param props.q - The text searched for.
 * @param props.onFilter - Sets the address's filter.
 * @returns The list.
 */
function ModelRows({
  environments,
  namespaces,
  environment,
  namespace,
  q,
  onFilter,
}: ModelRowsProps): JSX.Element {
  const { t } = useTranslation();
  const [typed, setTyped] = useTypedText(q);
  useEffect(() => {
    if (typed === q) return undefined;
    const timer = setTimeout(() => {
      onFilter({ environment, namespace, q: typed }, true);
    }, SEARCH_PAUSE_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [typed, q, environment, namespace, onFilter]);
  const load = useCallback(
    (cursor: string | null) => listModels(environment, { namespace, q, cursor }),
    [environment, namespace, q],
  );
  const pages = useCursorPages(JSON.stringify([environment, namespace, q]), load);
  const rows = pages.items ?? [];
  const filtered = namespace !== "" || q !== "";
  return (
    <ViewList
      pages={pages}
      rowCount={rows.length}
      empty={
        filtered
          ? t("models.list.noMatch", { environment: markedText(environment) })
          : t("models.list.none", { environment: markedText(environment) })
      }
      emptyNext={filtered ? undefined : <p>{t("models.list.noneHow")}</p>}
      region={t("models.list.region")}
      rowsOpen
      scroll="models-scroll"
      toolbar={{
        count: "models.list",
        search: (
          <SearchField className="field" value={typed} onChange={setTyped}>
            <Label className="visually-hidden">{t("models.list.find")}</Label>
            <Input placeholder={t("models.list.find")} maxLength={MAX_Q} />
          </SearchField>
        ),
        filters: (
          <>
            <EnvironmentPicker
              environments={environments}
              value={environment}
              label={t("models.list.environment")}
              onChange={(chosen) => {
                setTyped("");
                onFilter({ environment: chosen, namespace: "", q: "" });
              }}
            />
            <ChoiceMenu
              className="models-filter"
              label={t("models.list.namespace")}
              choices={[
                { id: ALL_NAMESPACES, text: t("models.list.allNamespaces") },
                ...namespaces.map((path) => ({ id: `ns:${path}`, text: markedText(path) })),
              ]}
              selected={namespace === "" ? ALL_NAMESPACES : `ns:${namespace}`}
              onChoose={(id) => {
                onFilter({
                  environment,
                  namespace: id === ALL_NAMESPACES ? "" : id.slice("ns:".length),
                  q: typed,
                });
              }}
            />
          </>
        ),
      }}
      head={
        <tr>
          <th scope="col">{t("models.list.name")}</th>
          <th scope="col" className="number">
            {t("models.list.champion")}
          </th>
          <th scope="col" className="number">
            {t("models.list.challenger")}
          </th>
          <th scope="col">{t("models.list.drift")}</th>
          <th scope="col" className="number">
            {t("models.list.versions")}
          </th>
          <th scope="col">{t("models.list.format")}</th>
          <th scope="col">{t("models.list.trained")}</th>
          <th scope="col">
            <span className="visually-hidden">{t("list.open")}</span>
          </th>
        </tr>
      }
    >
      {rows.map((model) => (
        <ModelRow key={model.uuid} model={model} environment={environment} />
      ))}
    </ViewList>
  );
}

/**
 * The environments a person may read, as links that open their models.
 *
 * @param props - The environments.
 * @param props.environments - The environments.
 * @returns The sentence and the links.
 */
function ChooseEnvironment({
  environments,
}: {
  readonly environments: readonly EnvironmentChoice[];
}): JSX.Element {
  const { t } = useTranslation();
  return (
    <div className="empty">
      <p>{t("models.list.choose")}</p>
      <ul className="models-choose" aria-label={t("models.list.chooseLabel")}>
        {environments.map((environment) => (
          <li key={environment.name}>
            <Link className="button" to={modelsPath(environment.name)}>
              <VisibleText text={environment.name} />
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Renders the Models list of the environment the address names (`?env=`), filtered by its
 * namespace (`?namespace=`) and text (`?q=`). An address that names no environment, or one the
 * person may not read, asks for one of those they may read and sends no read of models, so the
 * page never tells a hidden environment from a missing one.
 *
 * @returns The page.
 */
export function ModelList(): JSX.Element {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const resource = useResource(readPlaces);
  const environment = params.get("env");
  const setFilter = useCallback(
    (filter: ModelsFilter, replace = false) => {
      setParams(new URLSearchParams(modelsPath(filter.environment, filter).split("?")[1]), {
        replace,
      });
    },
    [setParams],
  );
  const places = resource.data;
  let body: JSX.Element;
  if (places === undefined) {
    body =
      resource.error === null ? (
        <ListSkeleton />
      ) : (
        <ReadFailed message={resource.error} onRetry={resource.reload} />
      );
  } else if (places.environments.length === 0) {
    body = (
      <div className="empty">
        <p>{t("models.list.noEnvironment")}</p>
      </div>
    );
  } else if (
    environment === null ||
    !places.environments.some((choice) => choice.name === environment)
  ) {
    body = <ChooseEnvironment environments={places.environments} />;
  } else {
    body = (
      <ModelRows
        key={environment}
        environments={places.environments}
        namespaces={places.namespaces.get(environment) ?? []}
        environment={environment}
        namespace={params.get("namespace") ?? ""}
        q={params.get("q") ?? ""}
        onFilter={setFilter}
      />
    );
  }
  return <Page title={t("areas.models.name")}>{body}</Page>;
}
