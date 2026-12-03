/**
 * A project version's page, which a deploy's commit in Jobs › Deploys opens: who deployed which
 * commit of which repository where and when, the package indexes its builds install from, and its
 * assets and checks. It reads the version without any SQL, so loading it records nothing in the
 * audit log; a row opens one source, and only that read is recorded.
 *
 * @packageDocumentation
 */
import { Fragment, type JSX, lazy, Suspense, useCallback, useId } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { getProjectVersion, type ProjectVersionOut } from "../api/projectVersions";
import { ReadFailed } from "../catalog/ReadFailed";
import { packageIndexPath } from "../settings/packageIndexPaths";
import { useAddressDialog } from "../shell/addressDialog";
import { Page } from "../shell/Page";
import { useResource } from "../shell/useResource";
import { useWhen } from "../shell/useWhen";
import { VisibleText } from "../shell/VisibleText";
import "./deployStrings";
import { Fact } from "./Fact";
import { deploysPath } from "./paths";
import "./projectVersionStrings";
import { Reading } from "./Reading";

// The lists and the source's dialog are chunks of their own: the facts and headings come first.
const AssetList = lazy(() =>
  import("./ProjectVersionEntries").then((m) => ({ default: m.AssetList })),
);
const CheckList = lazy(() =>
  import("./ProjectVersionEntries").then((m) => ({ default: m.CheckList })),
);
const WithheldNotes = lazy(() =>
  import("./ProjectVersionEntries").then((m) => ({ default: m.WithheldNotes })),
);
const ProjectVersionSource = lazy(() => import("./ProjectVersionSource"));

/** How many characters of the commit the title shows; the facts show all of it. */
const SHORT_COMMIT = 7;

/** Properties of {@link SourceFromAddress}. */
interface SourceFromAddressProps {
  /** The version's environment. */
  readonly environment: string;
  /** The version's id. */
  readonly id: string;
  /** The version's commit, whole. */
  readonly commit: string;
}

/**
 * The dialog of the source the address names (`?asset=<table>` or `?check=<name>`; an asset
 * first when it names both). It closes as {@link useAddressDialog} says: back when a row opened
 * it, else by dropping the key, the focus then on the row's link. Each open is a new dialog, which
 * reads the source once.
 *
 * @param props - The version.
 * @param props.environment - The version's environment.
 * @param props.id - The version's id.
 * @param props.commit - The version's commit.
 * @returns The dialog, or nothing.
 */
function SourceFromAddress({
  environment,
  id,
  commit,
}: SourceFromAddressProps): JSX.Element | null {
  const asset = useAddressDialog("asset");
  const check = useAddressDialog("check");
  const [kind, open] =
    asset.asked !== null ? (["asset", asset] as const) : (["check", check] as const);
  if (open.asked === null) {
    return null;
  }
  return (
    <Suspense fallback={null}>
      <ProjectVersionSource
        key={`${kind}=${open.asked}`}
        environment={environment}
        id={id}
        commit={commit}
        kind={kind}
        name={open.asked}
        onClose={open.close}
      />
    </Suspense>
  );
}

/** Properties of {@link VersionBody}. */
interface VersionBodyProps {
  /** The version, without SQL. */
  readonly version: ProjectVersionOut;
}

/**
 * The version's facts, then its assets and checks under headings that count them (no Checks
 * without a check), then why some SQL is not shown, and the source's dialog.
 *
 * @param props - The version.
 * @param props.version - The version.
 * @returns The body.
 */
function VersionBody({ version }: VersionBodyProps): JSX.Element {
  const { t } = useTranslation();
  const when = useWhen();
  const assetsId = useId();
  const checksId = useId();
  const assets = version.manifest.assets ?? [];
  const checks = version.manifest.checks ?? [];
  const indexes = version.manifest.package_indexes ?? [];
  const name = version.deployed_by_name ?? null;
  const loading = <Reading label={t("jobs.version.loadingList")} />;
  return (
    <div className="panel-stack">
      <section className="flat-panel">
        <dl className="jobs-facts-list">
          <Fact term={t("jobs.version.repository")}>
            <VisibleText text={version.repository} />
          </Fact>
          <Fact term={t("jobs.version.commit")}>
            <code className="jobs-commit">
              <VisibleText text={version.commit_sha} />
            </code>
          </Fact>
          <Fact term={t("jobs.version.environment")}>
            <VisibleText text={version.environment} />
          </Fact>
          <Fact term={t("jobs.version.deployed")}>
            <time dateTime={version.created_at}>{when(version.created_at)}</time>
          </Fact>
          <Fact term={t("jobs.version.deployedBy")}>
            {name === null ? (
              <span className="jobs-deleted">{t("jobs.deploys.deletedAccount")}</span>
            ) : (
              <VisibleText text={name} />
            )}
          </Fact>
          <Fact term={t("jobs.version.packageIndexes")}>
            {indexes.length === 0
              ? t("jobs.version.noPackageIndexes")
              : indexes.map((index, at) => (
                  <Fragment key={index}>
                    {at > 0 && ", "}
                    <Link to={packageIndexPath(index)}>
                      <VisibleText text={index} />
                    </Link>
                  </Fragment>
                ))}
          </Fact>
        </dl>
      </section>
      <section className="flat-panel" aria-labelledby={assetsId}>
        <div className="panel-head">
          <h2 className="panel-title" id={assetsId}>
            {t("jobs.version.assets", { count: assets.length })}
          </h2>
        </div>
        <Suspense fallback={loading}>
          <AssetList assets={assets} />
        </Suspense>
      </section>
      {checks.length > 0 && (
        <section className="flat-panel" aria-labelledby={checksId}>
          <div className="panel-head">
            <h2 className="panel-title" id={checksId}>
              {t("jobs.version.checks", { count: checks.length })}
            </h2>
          </div>
          <Suspense fallback={loading}>
            <CheckList checks={checks} />
          </Suspense>
        </section>
      )}
      <Suspense fallback={null}>
        <WithheldNotes entries={[...assets, ...checks]} />
      </Suspense>
      <SourceFromAddress
        environment={version.environment}
        id={version.id}
        commit={version.commit_sha}
      />
    </div>
  );
}

/** Properties of {@link ProjectVersionPage}. */
export interface ProjectVersionPageProps {
  /** The version's environment, as the address names it. */
  readonly environment: string;
  /** The version's id, as the address names it. */
  readonly id: string;
}

/**
 * The page, titled by the repository and the short commit, under Jobs › Deploys. A version the
 * environment does not have, or one in an environment the person may not read, says so with the
 * way back to Deploys; any other failure has Try again.
 *
 * @param props - The version the address names.
 * @param props.environment - Its environment.
 * @param props.id - Its id.
 * @returns The page.
 */
export default function ProjectVersionPage({
  environment,
  id,
}: ProjectVersionPageProps): JSX.Element {
  const { t } = useTranslation();
  const load = useCallback(() => getProjectVersion(environment, id), [environment, id]);
  const version = useResource(load);
  const data = version.data;
  const status = version.failure?.status;
  let body: JSX.Element;
  if (data !== undefined) {
    body = <VersionBody version={data} />;
  } else if (version.error === null) {
    body = <Reading label={t("jobs.version.loading")} />;
  } else if (status === 404 || status === 403) {
    body = (
      <div className="read-failed">
        <p role="alert">
          {t(status === 404 ? "jobs.version.missing" : "jobs.version.refused", { environment })}
        </p>
        <Link className="button" to={deploysPath(environment)}>
          {t("jobs.version.toDeploys")}
        </Link>
      </div>
    );
  } else {
    body = <ReadFailed message={version.error} onRetry={version.reload} />;
  }
  return (
    <Page
      title={
        data === undefined
          ? t("jobs.version.name")
          : t("jobs.version.title", {
              repository: data.repository,
              commit: data.commit_sha.slice(0, SHORT_COMMIT),
            })
      }
      trail={[
        { to: "/jobs", label: t("areas.jobs.name") },
        { to: deploysPath(environment, data?.repository ?? null), label: t("jobs.tabs.deploys") },
      ]}
    >
      {body}
    </Page>
  );
}
