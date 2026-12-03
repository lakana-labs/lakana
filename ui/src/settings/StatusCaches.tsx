/**
 * Settings › Status: the caches each worker measured, under the workers' list.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import type { StatusWorkerOut, WorkerCachesOut } from "../api";
import { formatBytes } from "../catalog/format";
import { useWhen } from "../shell/useWhen";
import { VisibleText } from "../shell/VisibleText";
import { StatusGlyph } from "../status/StatusGlyph";
import { sorted } from "./StatusWorkers";
import "./statusStrings";

/** Properties of {@link StatusCaches}. */
export interface StatusCachesProps {
  /** Every registered worker. */
  readonly workers: readonly StatusWorkerOut[];
}

/**
 * The caches of the workers: Python environments, packages and task directories, as each worker
 * last measured them. A worker has no page, so the rows open nothing. Workers that share a cache
 * volume show the same figures, which the line below the list says. A lost worker's host carries
 * its state word, as in the workers' list, so it is told from the worker that replaced it on the
 * same host.
 *
 * @param props - The workers.
 * @param props.workers - Every registered worker.
 * @returns The heading, the list and the line, or nothing without a worker.
 */
export function StatusCaches({ workers }: StatusCachesProps): JSX.Element | null {
  const { t, i18n } = useTranslation();
  const when = useWhen();
  if (workers.length === 0) return null;
  const dash = t("settings.statusPage.notReported");
  const size = (caches: WorkerCachesOut, bytes: number): string => {
    const text = formatBytes(bytes, i18n.language);
    return caches.complete ? text : t("settings.statusPage.atLeast", { size: text });
  };
  const packages = (caches: WorkerCachesOut): string => {
    const text = size(caches, caches.packages_bytes);
    const limit = caches.packages_limit_bytes ?? null;
    if (limit === null) return text;
    return limit > 0
      ? t("settings.statusPage.packagesOf", {
          size: text,
          limit: formatBytes(limit, i18n.language),
        })
      : t("settings.statusPage.neverTrimmed", { size: text });
  };
  return (
    <>
      <h3>{t("settings.statusPage.caches")}</h3>
      <div
        className="list-scroll status-caches"
        role="region"
        aria-label={t("settings.statusPage.cachesRegion")}
        // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
      >
        <table className="list list-static">
          <thead>
            <tr>
              <th scope="col">{t("settings.statusPage.host")}</th>
              <th scope="col" className="number">
                {t("settings.statusPage.cacheEnvironments")}
              </th>
              <th scope="col" className="number">
                {t("settings.statusPage.cachePackages")}
              </th>
              <th scope="col" className="number">
                {t("settings.statusPage.cacheTasks")}
              </th>
              <th scope="col">{t("settings.statusPage.measured")}</th>
            </tr>
          </thead>
          <tbody>
            {sorted(workers).map((worker) => {
              const caches = worker.caches ?? null;
              return (
                <tr key={worker.id}>
                  <td>
                    <span className="row-name">
                      <VisibleText text={worker.host} />
                    </span>
                    {worker.status === "lost" && (
                      <>
                        {" "}
                        <span className="status-word">
                          <StatusGlyph kind="failed" />
                          {t(
                            worker.replaced
                              ? "settings.statusPage.lostReplaced"
                              : "settings.statusPage.lost",
                          )}
                        </span>
                      </>
                    )}
                  </td>
                  <td className="number">
                    {caches === null ? dash : size(caches, caches.environments_bytes)}
                  </td>
                  <td className="number">{caches === null ? dash : packages(caches)}</td>
                  <td className="number">
                    {caches === null ? dash : size(caches, caches.tasks_bytes)}
                  </td>
                  <td>
                    {caches === null
                      ? t("settings.statusPage.notMeasured")
                      : when(caches.measured_at)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="status-note">{t("settings.statusPage.cachesShared")}</p>
    </>
  );
}
