/**
 * Home's Your work, for people who may deploy: their jobs as rows that open them, and their
 * repositories with the last deploy in each environment.
 *
 * @packageDocumentation
 */
import { type JSX, useId } from "react";
import { useTranslation } from "react-i18next";

import { getWork, type WorkRepositoryOut } from "../api";
import { Loaded } from "../shell/Loaded";
import { useResource } from "../shell/useResource";
import { useWhen } from "../shell/useWhen";
import { StatusLabel } from "../status/StatusLabel";
import { deployStatusKind, runStatusKind } from "../jobs/status";
import { EnvironmentLabel } from "../shell/EnvironmentLabel";
import { objectPath } from "./links";
import { ObjectRow, ObjectTable } from "./ObjectRows";
import { VisibleText } from "../shell/VisibleText";

/** Properties of {@link Repository}. */
interface RepositoryProps {
  /** The repository. */
  readonly repository: WorkRepositoryOut;
}

/**
 * One repository: its name, then each environment with the state and time of its last deploy.
 * It has no page of its own yet, so it is not a row that opens.
 *
 * @param props - The repository.
 * @param props.repository - The repository.
 * @returns The list item.
 */
function Repository({ repository }: RepositoryProps): JSX.Element {
  const { t } = useTranslation();
  const when = useWhen();
  const name = useId();
  return (
    <li aria-labelledby={name}>
      <span className="home-repo-name" id={name}>
        <VisibleText text={repository.name} />
      </span>
      <ul className="home-deploys">
        {repository.environments.map((deploy) => (
          <li key={deploy.environment}>
            <EnvironmentLabel environment={deploy.environment} />
            {deploy.last_deploy_status === null ? (
              <span>{t("home.work.neverDeployed")}</span>
            ) : (
              <StatusLabel
                kind={deployStatusKind(deploy.last_deploy_status)}
                value={deploy.last_deploy_status}
              />
            )}
            {deploy.last_deploy_at !== null && (
              <span className="home-when">{when(deploy.last_deploy_at)}</span>
            )}
          </li>
        ))}
      </ul>
    </li>
  );
}

/**
 * Lists the person's jobs and repositories; read once when Home opens.
 *
 * @returns The section.
 */
export function YourWork(): JSX.Element {
  const { t } = useTranslation();
  const heading = useId();
  const repositories = useId();
  const work = useResource(getWork);
  return (
    <section className="home-section" aria-labelledby={heading}>
      <h2 id={heading}>{t("home.work.title")}</h2>
      <Loaded resource={work}>
        {(found) =>
          found.jobs.length === 0 && found.repositories.length === 0 ? (
            <p className="empty">{t("home.work.none")}</p>
          ) : (
            <>
              {found.jobs.length > 0 && (
                <ObjectTable column={t("home.work.lastRun")}>
                  {found.jobs.map((job) => (
                    <ObjectRow
                      key={`${job.environment} ${job.repository} ${job.job}`}
                      to={objectPath("job", job.environment, `${job.repository}/${job.job}`)}
                      name={job.job}
                      environment={job.environment}
                      second={job.repository}
                      aside={
                        job.last_run_status === null ? (
                          t("home.work.neverRun")
                        ) : (
                          <StatusLabel
                            kind={runStatusKind(job.last_run_status)}
                            value={job.last_run_status}
                          />
                        )
                      }
                    />
                  ))}
                </ObjectTable>
              )}
              {found.repositories.length > 0 && (
                <>
                  <h3 id={repositories}>{t("home.work.repositories")}</h3>
                  <ul className="home-repos" aria-labelledby={repositories}>
                    {found.repositories.map((repository) => (
                      <Repository key={repository.name} repository={repository} />
                    ))}
                  </ul>
                </>
              )}
            </>
          )
        }
      </Loaded>
    </section>
  );
}
