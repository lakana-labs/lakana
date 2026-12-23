/**
 * What the Models area's pages share: a model's name and breadcrumb, the one permission state of
 * every page under a model, a commit, a person, an arm with its share and a link to a table or a
 * run that may not be there.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";
import { type JSX, type ReactNode, useId } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { ApiError } from "../api/client";
import type { ModelRef } from "../api/models";
import { Unknown } from "../catalog/cells";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { splitDotted, tablePath } from "../catalog/paths";
import { ReadFailed } from "../catalog/ReadFailed";
import { jobRunPath, projectVersionPath } from "../jobs/paths";
import type { Crumb } from "../shell/Breadcrumbs";
import type { Resource } from "../shell/useResource";
import { markedText, VisibleText } from "../shell/VisibleText";
import { modelPath, modelsPath } from "./paths";
import { PointerPill, shareText } from "./words";
import "./modelStrings";

/** How many characters of a commit a page shows. */
const SHORT_COMMIT = 7;

/** How many characters of a run's id a page shows. */
const SHORT_RUN = 8;

/**
 * A model's dotted name, as its pages are titled.
 *
 * @param ref - The model.
 * @returns `namespace.name`.
 */
export function modelTitle(ref: ModelRef): string {
  return markedText(`${ref.namespace}.${ref.name}`);
}

/**
 * The breadcrumb above a page of the area: Models, and the model for a page below it.
 *
 * @param t - The translation function.
 * @param ref - The model.
 * @param below - Whether the page is below the model's (a version, a test).
 * @returns The parts.
 */
export function modelTrail(t: TFunction, ref: ModelRef, below: boolean): readonly Crumb[] {
  const area = { to: modelsPath(ref.environment), label: t("areas.models.name") };
  return below ? [area, { to: modelPath(ref), label: modelTitle(ref) }] : [area];
}

/**
 * Whether a read under a model was refused or found nothing. The server answers 403 alike
 * whether or not the model exists, and 404 only to a reader of the name, so both get the same
 * words and the interface asks nothing more to tell them apart.
 *
 * @param failure - What the read threw, or null.
 * @returns True for 403 and 404.
 */
export function isRefusal(failure: ApiError | null): boolean {
  return failure instanceof ApiError && (failure.status === 403 || failure.status === 404);
}

/**
 * The one permission state of every page under a model: the same words for a model, a version
 * or a test that is not there and one the person may not read, with the next step.
 *
 * @param props - The model.
 * @param props.modelRef - The model the address names.
 * @returns The sentences and the way back.
 */
export function Refused({ modelRef }: { readonly modelRef: ModelRef }): JSX.Element {
  const { t } = useTranslation();
  return (
    <div className="empty">
      <p>{t("models.page.refused")}</p>
      <p>
        {t("models.page.refusedNext", {
          name: modelTitle(modelRef),
          environment: markedText(modelRef.environment),
        })}
      </p>
      <Link className="button" to={modelsPath(modelRef.environment)}>
        {t("models.page.back")}
      </Link>
    </div>
  );
}

/** Properties of {@link Unread}. */
export interface UnreadProps {
  /** The model. */
  readonly modelRef: ModelRef;
  /** The page's own read. */
  readonly resource: Resource<unknown>;
}

/**
 * What a page shows while its own read has not given it its record: the one refusal for a 403
 * or a 404, a skeleton while the read runs, or what failed with a way to try again. The page
 * keeps its own frame around it, so its heading stays in place when the record comes.
 *
 * @param props - The model and the read.
 * @param props.modelRef - The model.
 * @param props.resource - The read.
 * @returns The page's body.
 */
export function Unread({ modelRef, resource }: UnreadProps): JSX.Element {
  if (isRefusal(resource.failure)) {
    return <Refused modelRef={modelRef} />;
  }
  return resource.error === null ? (
    <ListSkeleton />
  ) : (
    <ReadFailed message={resource.error} onRetry={resource.reload} />
  );
}

/**
 * A flat panel with its heading, named by it.
 *
 * @param props - The heading and the content.
 * @param props.heading - The panel's name.
 * @param props.children - Its content.
 * @returns The panel.
 */
export function Panel({
  heading,
  children,
}: {
  readonly heading: string;
  readonly children: ReactNode;
}): JSX.Element {
  const id = useId();
  return (
    <section className="flat-panel" aria-labelledby={id}>
      <h2 className="panel-title" id={id}>
        {heading}
      </h2>
      {children}
    </section>
  );
}

/**
 * A commit, short, linking to the project version it came with when there is one.
 *
 * @param props - The commit and its project version.
 * @param props.environment - The environment.
 * @param props.sha - The commit; null when there is none (an undeploy).
 * @param props.projectVersion - The project version; null when not known.
 * @returns The commit, or a dash.
 */
export function Commit({
  environment,
  sha,
  projectVersion,
}: {
  readonly environment: string;
  readonly sha: string | null;
  readonly projectVersion: string | null;
}): JSX.Element {
  const { t } = useTranslation();
  if (sha === null) {
    return <Unknown words={t("models.version.notKnown")} />;
  }
  const short = (
    <code>
      <VisibleText text={sha.slice(0, SHORT_COMMIT)} />
    </code>
  );
  return projectVersion === null ? (
    short
  ) : (
    <Link to={projectVersionPath(environment, projectVersion)}>{short}</Link>
  );
}

/**
 * A person's name, or a dash for one the server does not name (deleted, or a task token).
 *
 * @param props - The name.
 * @param props.name - The name, or null.
 * @returns The name.
 */
export function Person({ name }: { readonly name: string | null }): JSX.Element {
  const { t } = useTranslation();
  return name === null ? (
    <Unknown words={t("models.version.notKnown")} />
  ) : (
    <VisibleText text={name} />
  );
}

/**
 * A run, as a link to its page by the start of its id; a dash where the server names none.
 *
 * @param props - The run.
 * @param props.environment - The environment.
 * @param props.runId - The run's id, or null.
 * @returns The link.
 */
export function RunLink({
  environment,
  runId,
}: {
  readonly environment: string;
  readonly runId: string | null;
}): JSX.Element {
  const { t } = useTranslation();
  return runId === null ? (
    <Unknown words={t("models.version.notKnown")} />
  ) : (
    <Link to={jobRunPath(environment, runId)}>
      {t("models.version.runName", { id: runId.slice(0, SHORT_RUN) })}
    </Link>
  );
}

/**
 * A table the server named, as a link to its Catalog page; a name it cannot split, as sent.
 *
 * @param props - The table.
 * @param props.environment - The environment.
 * @param props.dotted - Its dotted name.
 * @returns The link.
 */
export function TableLink({
  environment,
  dotted,
}: {
  readonly environment: string;
  readonly dotted: string;
}): JSX.Element {
  const parts = splitDotted(dotted);
  return parts === null ? (
    <VisibleText text={dotted} />
  ) : (
    <Link to={tablePath(environment, parts.namespace, parts.name)}>
      <VisibleText text={dotted} />
    </Link>
  );
}

/**
 * An A/B test's arms, each pointer with its share, in the order of their names.
 *
 * @param props - The arms.
 * @param props.arms - Pointer to share in basis points.
 * @returns The arms, or a dash for none.
 */
export function ArmShares({
  arms,
}: {
  readonly arms: Readonly<Record<string, number>> | null;
}): JSX.Element {
  const { t } = useTranslation();
  const entries = Object.entries(arms ?? {}).sort(([a], [b]) => a.localeCompare(b));
  if (entries.length === 0) {
    return <Unknown words={t("models.test.noArms")} />;
  }
  return (
    <span className="models-arms">
      {entries.map(([arm, share]) => (
        <span key={arm} className="models-arm">
          <PointerPill pointer={arm} /> {shareText(t, share)}
        </span>
      ))}
    </span>
  );
}

/** One column head of {@link HeadRow}. */
export interface Column {
  /** The column's name. */
  readonly label: string;
  /** Whether it holds numbers, which are right-aligned. */
  readonly number?: boolean;
  /** Whether its name is for screen readers only, as for a column of boxes. */
  readonly hidden?: boolean;
}

/**
 * The head row of one of the area's lists: its column names, and a column for the `›` of a list
 * whose rows open their object.
 *
 * @param props - The columns.
 * @param props.columns - The visible columns, in order.
 * @param props.open - Whether each row ends in `›`; no by default.
 * @returns The row.
 */
export function HeadRow({
  columns,
  open = false,
}: {
  readonly columns: readonly Column[];
  readonly open?: boolean;
}): JSX.Element {
  const { t } = useTranslation();
  return (
    <tr>
      {columns.map((column) => (
        <th
          key={column.label}
          scope="col"
          className={column.number === true ? "number" : undefined}
        >
          {column.hidden === true ? (
            <span className="visually-hidden">{column.label}</span>
          ) : (
            column.label
          )}
        </th>
      ))}
      {open && (
        <th scope="col">
          <span className="visually-hidden">{t("list.open")}</span>
        </th>
      )}
    </tr>
  );
}
