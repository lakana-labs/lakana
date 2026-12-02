/**
 * The notice above the page while one of the person's own API tokens stops working within
 * seven days: which token, when, and where to make a new one.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { Trans, useTranslation } from "react-i18next";
import { Link } from "react-router";

import { useMe } from "../shell/me";
import { useWhen } from "../shell/useWhen";
import { VisibleText } from "../shell/VisibleText";

/**
 * Renders one line per own token that ends soon, the soonest first, as whoami names them. The
 * notice goes once the token is replaced and revoked, or has ended.
 *
 * @returns The notice, or nothing.
 */
export function TokenExpiryNote(): JSX.Element | null {
  const { t } = useTranslation();
  const when = useWhen();
  const tokens = useMe().expiringTokens ?? [];
  if (tokens.length === 0) {
    return null;
  }
  return (
    <section className="notices" aria-label={t("notices.tokenExpiry.label")}>
      <ul className="notices-list">
        {tokens.map((token) => (
          <li className="notice" key={token.key_id}>
            <p>
              <Trans
                t={t}
                i18nKey="notices.tokenExpiry.line"
                values={{ date: when(token.expires_at) }}
                components={{
                  name: <VisibleText text={token.name} />,
                  tokens: <Link to="/account" />,
                }}
              />
            </p>
          </li>
        ))}
      </ul>
    </section>
  );
}
