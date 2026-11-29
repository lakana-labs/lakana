/**
 * A personal token's expiry in a list, with the mark of a token that lives longer than the
 * instance's token policy now allows, and the sentence that explains the mark under the list.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import type { TokenOut } from "../api/tokens";
import { useWhen } from "../shell/useWhen";
import "./tokens.css";
import "./tokenStrings";

/**
 * Whether a token is marked as past the policy.
 *
 * @param token - The token.
 * @returns True when the server says so.
 */
function exceedsPolicy(token: TokenOut): boolean {
  return token.exceeds_policy === true;
}

/**
 * A token's Expires cell: its date or "never", and "Exceeds policy" as a warning pill.
 *
 * @param props - The token.
 * @param props.token - The token.
 * @returns The cell.
 */
export function ExpiresCell({ token }: { readonly token: TokenOut }): JSX.Element {
  const { t } = useTranslation();
  const when = useWhen();
  return (
    <td>
      <span className="token-expiry">
        <span>{token.expires_at === null ? t("tokens.never") : when(token.expires_at)}</span>
        {exceedsPolicy(token) && <span className="pill pill-warn">{t("tokens.exceeds")}</span>}
      </span>
    </td>
  );
}

/**
 * The sentence under a list that has a token past the policy: what the mark means and what to
 * do. Nothing when no token is marked.
 *
 * @param props - The tokens listed.
 * @param props.tokens - The tokens.
 * @returns The note, or nothing.
 */
export function ExceedsNote({
  tokens,
}: {
  readonly tokens: readonly TokenOut[];
}): JSX.Element | null {
  const { t } = useTranslation();
  return tokens.some(exceedsPolicy) ? (
    <p className="panel-note">{t("tokens.exceedsNote")}</p>
  ) : null;
}
