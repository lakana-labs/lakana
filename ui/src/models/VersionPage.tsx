/**
 * A model version's page: its format (with the warning for one that runs code when loaded), the
 * library and class that made it, when, by whom and by which run and commit it was stored, the
 * pointers that name it and how it drifts.
 *
 * @packageDocumentation
 */
import "./models.css";

import { type JSX, useCallback } from "react";
import { useTranslation } from "react-i18next";

import { getModelVersion, type ModelRef, type ModelVersionOut } from "../api/models";
import { Unknown, When } from "../catalog/cells";
import { ListSkeleton } from "../catalog/ListSkeleton";
import { ReadFailed } from "../catalog/ReadFailed";
import { NotFound } from "../shell/NotFound";
import { Page } from "../shell/Page";
import { useResource } from "../shell/useResource";
import { VisibleText } from "../shell/VisibleText";
import { Commit, isRefusal, modelTrail, Person, Refused, RunLink } from "./frame";
import { DriftState, formatWord, PointerPill, RunsCodePill } from "./words";
import "./modelStrings";

/** The largest version number the server takes, as its routes bound it. */
const MAX_VERSION = 2 ** 31 - 1;

/**
 * The version an address names: a positive number, or `current`.
 *
 * @param text - The address's part.
 * @returns The version, or null for anything else.
 */
function versionOf(text: string): number | "current" | null {
  if (text === "current") {
    return "current";
  }
  if (!/^[1-9]\d*$/u.test(text)) {
    return null;
  }
  const number = Number(text);
  return number <= MAX_VERSION ? number : null;
}

/**
 * The version's facts.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version.
 * @returns The panel.
 */
function VersionFacts({
  modelRef: ref,
  version,
}: {
  readonly modelRef: ModelRef;
  readonly version: ModelVersionOut;
}): JSX.Element {
  const { t } = useTranslation();
  const library =
    version.library === null
      ? null
      : version.library_version === null
        ? version.library
        : t("models.version.libraryVersion", {
            library: version.library,
            version: version.library_version,
          });
  return (
    <section className="flat-panel" aria-label={t("models.version.facts")}>
      {version.runs_code && (
        <p className="step-warning models-runs-code-note">
          <RunsCodePill /> {t("models.words.runsCodeSentence")}
        </p>
      )}
      <dl className="fact-list">
        <dt>{t("models.version.format")}</dt>
        <dd>{formatWord(t, version.format)}</dd>
        <dt>{t("models.version.library")}</dt>
        <dd>
          {library === null ? (
            <Unknown words={t("models.version.notKnown")} />
          ) : (
            <VisibleText text={library} />
          )}
        </dd>
        <dt>{t("models.version.modelClass")}</dt>
        <dd>
          {version.model_class === null ? (
            <Unknown words={t("models.version.notKnown")} />
          ) : (
            <code>
              <VisibleText text={version.model_class} />
            </code>
          )}
        </dd>
        <dt>{t("models.version.created")}</dt>
        <dd>
          <When iso={version.created_at} never="" />
        </dd>
        <dt>{t("models.version.createdBy")}</dt>
        <dd>
          <Person name={version.created_by} />
        </dd>
        <dt>{t("models.version.run")}</dt>
        <dd>
          <RunLink environment={ref.environment} runId={version.run_id} />
        </dd>
        <dt>{t("models.version.commit")}</dt>
        <dd>
          <Commit
            environment={ref.environment}
            sha={version.commit_sha}
            projectVersion={version.project_version_id}
          />
        </dd>
        <dt>{t("models.version.pointers")}</dt>
        <dd>
          {version.pointers.length === 0 ? (
            t("models.version.noPointers")
          ) : (
            <span className="models-pills">
              {version.pointers.map((pointer) => (
                <PointerPill key={pointer} pointer={pointer} />
              ))}
            </span>
          )}
        </dd>
        <dt>{t("models.version.drift")}</dt>
        <dd>
          <DriftState summary={version.drift} />
        </dd>
        {version.deleted_at !== null && (
          <>
            <dt>{t("models.version.deleted")}</dt>
            <dd>
              <When iso={version.deleted_at} never="" /> <Person name={version.deleted_by} />
            </dd>
          </>
        )}
      </dl>
    </section>
  );
}

/** Properties of {@link VersionPage}. */
export interface VersionPageProps {
  /** The model the address names. */
  readonly modelRef: ModelRef;
  /** The version as the address names it: a number, or `current`. */
  readonly version: string;
}

/**
 * Reads the version, then shows its facts. An address that names no version is not found
 * without a read; a version the person may not read and one that does not exist get the same
 * words as a model, and no other read is sent for them.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version as the address names it.
 * @returns The page.
 */
export function VersionPage({ modelRef: ref, version: text }: VersionPageProps): JSX.Element {
  const number = versionOf(text);
  return number === null ? <NotFound /> : <VersionRead modelRef={ref} version={number} />;
}

/**
 * Reads one version and renders its page.
 *
 * @param props - The model and the version.
 * @param props.modelRef - The model.
 * @param props.version - The version's number, or `current`.
 * @returns The page.
 */
function VersionRead({
  modelRef: ref,
  version: number,
}: {
  readonly modelRef: ModelRef;
  readonly version: number | "current";
}): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(() => getModelVersion(ref, number), [ref, number]);
  const resource = useResource(load);
  const version = resource.data;
  const title = t("models.version.title", {
    version: version === undefined ? String(number) : String(version.version),
  });
  const trail = modelTrail(t, ref, true);
  let body: JSX.Element;
  if (isRefusal(resource.failure)) {
    body = <Refused modelRef={ref} />;
  } else if (version === undefined) {
    body =
      resource.error === null ? (
        <ListSkeleton />
      ) : (
        <ReadFailed message={resource.error} onRetry={resource.reload} />
      );
  } else {
    body = <VersionFacts modelRef={ref} version={version} />;
  }
  return (
    <Page title={title} trail={trail}>
      {body}
    </Page>
  );
}
