/**
 * Whether a package index's credential secret is set in each environment the person reads.
 *
 * @remarks
 * "Set" means a secret of that name there is bound to this index, nothing more: the page never
 * sees the password, so it never promises that a build will sign in. Environments the person may
 * not read are left out by the server, and the page says nothing about them.
 * @packageDocumentation
 */
import { type JSX, useId } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { PackageIndexCredentialOut, PackageIndexOut } from "../api";
import { EnvironmentLabel } from "../shell/EnvironmentLabel";
import { markedName } from "../shell/VisibleText";
import { ServerState } from "../status/ServerState";
import type { StatusKind } from "../status/status";
import "./packageIndexPageStrings";
import { useSettingsViewer } from "./viewer";

const P = "settings.packageIndexes.credentials";

/** Each state's glyph. */
const KINDS: Readonly<Record<PackageIndexCredentialOut["state"], StatusKind>> = {
  set: "succeeded",
  not_bound: "warning",
  missing: "cancelled",
};

/** Settings › Access › Secrets. */
const SECRETS_PATH = "/settings/access/secrets";

/** Properties of {@link PackageIndexCredentials}. */
export interface PackageIndexCredentialsProps {
  /** The index; the page shows the panel only for one with a credential secret. */
  readonly index: PackageIndexOut & { readonly credential_secret: string };
}

/**
 * The states in a list of facts (its rows open nothing), what to do where the secret is not
 * set and, for someone who manages secrets where it is not, the way to Secrets.
 *
 * @param props - The index.
 * @param props.index - The index, with a credential secret.
 * @returns The panel.
 */
export function PackageIndexCredentials({ index }: PackageIndexCredentialsProps): JSX.Element {
  const { t } = useTranslation();
  const title = useId();
  const managed = new Set(useSettingsViewer().secretEnvironments);
  const secret = markedName(index.credential_secret);
  const states = index.credential_environments;
  const unset = (states ?? []).filter((row) => row.state !== "set");
  // Secrets opens on the first environment to fix that the person manages; with none, there is
  // nothing they could fix there, and no link.
  const first = unset.find((row) => managed.has(row.environment));
  return (
    <section className="flat-panel settings-panel" aria-labelledby={title}>
      <h2 id={title}>{t(`${P}.title`)}</h2>
      {states === undefined || states.length === 0 ? (
        <p>{t(states === undefined ? `${P}.olderServer` : `${P}.readsNone`)}</p>
      ) : (
        <>
          <p>{t(`${P}.secret`, { secret })}</p>
          <p>{t(`${P}.meaning`)}</p>
          <div
            className="list-scroll"
            role="region"
            aria-label={t(`${P}.region`)}
            // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            tabIndex={0}
          >
            <table className="list list-static">
              <thead>
                <tr>
                  <th scope="col">{t(`${P}.environment`)}</th>
                  <th scope="col">{t(`${P}.state`)}</th>
                </tr>
              </thead>
              <tbody>
                {states.map((row) => (
                  <tr key={row.environment}>
                    <td>
                      <span className="row-name">
                        <EnvironmentLabel environment={row.environment} />
                      </span>
                    </td>
                    <td>
                      <ServerState
                        glyphs={KINDS}
                        word={(state) => t(`${P}.states.${state}`)}
                        value={row.state}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {unset.length > 0 && (
            <>
              <p>{t(`${P}.todo`, { secret })}</p>
              {first !== undefined && (
                <p className="package-index-secrets">
                  <Link
                    to={`${SECRETS_PATH}?${new URLSearchParams({ environment: first.environment }).toString()}`}
                  >
                    {t(`${P}.openSecrets`)}
                  </Link>
                </p>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
