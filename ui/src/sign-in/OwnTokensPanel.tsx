/**
 * One's own API tokens on the account page: list them, create one after the passkey touch and
 * see it once, revoke one.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";
import { type JSX, useCallback, useId, useState } from "react";
import {
  Button,
  FieldError,
  Form,
  Heading,
  Input,
  Label,
  Text,
  TextField,
} from "react-aria-components";
import { useTranslation } from "react-i18next";

import { getSignInSettings, type SignInSettingsOut } from "../api";
import {
  createOwnToken,
  listOwnTokens,
  revokeToken,
  type TokenExpiry,
  type TokenIssueOut,
  type TokenOut,
} from "../api/tokens";
import { Choice } from "../access/Choice";
import { ExceedsNote, ExpiresCell } from "../access/TokenExpiry";
import { ShownOnce } from "../access/ShownOnce";
import "../access/tokens.css";
import "../access/tokenStrings";
import { ActionDialog } from "../shell/ActionDialog";
import { ConfirmDialog } from "../shell/ConfirmDialog";
import { CopyLine } from "../shell/CopyLine";
import { Loaded } from "../shell/Loaded";
import { PendingButton } from "../shell/PendingButton";
import { useFocusAfter } from "../shell/useFocusAfter";
import { useResource } from "../shell/useResource";
import { useWhen } from "../shell/useWhen";
import { markedText, VisibleText } from "../shell/VisibleText";
import { AttemptStatus, useAttempt } from "./Attempt";
import { type ListSortSpec, sortRows } from "../shell/listSort";
import { SortHeader } from "../shell/SortHeader";
import { useListSort } from "../shell/useListSort";
import { type ProviderAccount, TokenWindowLine } from "./ProviderSection";

/** Properties of {@link OwnTokensPanel}. */
export interface OwnTokensPanelProps {
  /** The person's own principal name. */
  readonly name: string;
  /** What the profile knows about the identity provider, for the tokens' window; or null. */
  readonly account?: ProviderAccount | null;
}

/**
 * Whether a token no longer works: revoked, or past its expiry.
 *
 * @param token - The token.
 * @param now - The time to judge expiry by.
 * @returns True once it has ended.
 */
function tokenEnded(token: TokenOut, now: number): boolean {
  return (
    token.revoked_at !== null || (token.expires_at !== null && Date.parse(token.expires_at) <= now)
  );
}

/**
 * Orders tokens as the panel lists them: the live ones first, then the ended ones, each newest
 * first.
 *
 * @param tokens - The tokens.
 * @param now - The time to judge expiry by.
 * @returns The tokens in that order.
 */
function inListOrder(tokens: readonly TokenOut[], now: number): readonly TokenOut[] {
  const newest = (a: TokenOut, b: TokenOut): number => b.created_at.localeCompare(a.created_at);
  return [
    ...tokens.filter((token) => !tokenEnded(token, now)).sort(newest),
    ...tokens.filter((token) => tokenEnded(token, now)).sort(newest),
  ];
}

/** The lifetimes offered besides the default and the maximum, in days. */
const OFFERED_DAYS = [7, 30, 90, 180, 365];

/** The default lifetime of a new token where the server does not name one. */
const DEFAULT_DAYS = 90;

/**
 * The expiries a new token may be given on this instance: lifetimes up to the maximum for
 * people, the default among them, and Never where the instance allows it. Without the settings
 * (still read, or refused) only the default is offered, which sends no expiry at all.
 *
 * @param t - The translation function.
 * @param settings - The sign-in settings, or undefined.
 * @returns The options, the shortest first.
 */
function expiryOptions(
  t: TFunction,
  settings: SignInSettingsOut | undefined,
): readonly { readonly id: string; readonly text: string }[] {
  const fallback = settings?.default_token_days ?? DEFAULT_DAYS;
  const longest = settings?.person_token_max_days ?? fallback;
  const days =
    settings === undefined
      ? [fallback]
      : [...new Set([...OFFERED_DAYS, fallback, longest])]
          .filter((count) => count <= longest)
          .sort((a, b) => a - b);
  const options = days.map((count) =>
    count === fallback
      ? { id: "default", text: t("tokens.own.defaultDays", { count }) }
      : { id: String(count), text: t("tokens.own.days", { count }) },
  );
  return settings?.allow_no_expiry === true
    ? [...options, { id: "never", text: t("tokens.own.never") }]
    : options;
}

/**
 * The expiry a chosen option sends.
 *
 * @param id - The option's id.
 * @returns The expiry.
 */
function expiryOf(id: string): TokenExpiry {
  return id === "default" || id === "never" ? id : Number(id);
}

/** Properties of {@link CreateTokenDialog}. */
interface CreateTokenDialogProps {
  /** The person's own principal name. */
  readonly owner: string;
  /** Closes the dialog; `sent` says whether a create was sent, so the list is read again. */
  readonly onClose: (sent: boolean) => void;
}

/**
 * Asks for the token's name, makes it after the passkey touch and shows it once with the
 * `lakana login` command. The token lives only in this dialog's state: Done and Escape unmount
 * the dialog, and the token with it. While the touch or the request runs the dialog cannot be
 * closed, so a token that is made is always shown.
 *
 * @param props - The owner and the close handler.
 * @param props.owner - The person's own principal name.
 * @param props.onClose - Closes the dialog.
 * @returns The dialog.
 */
function CreateTokenDialog({ owner, onClose }: CreateTokenDialogProps): JSX.Element {
  const { t } = useTranslation();
  const attempt = useAttempt();
  const when = useWhen();
  const [label, setLabel] = useState("");
  const [expiry, setExpiry] = useState("default");
  const settings = useResource(getSignInSettings);
  const [issued, setIssued] = useState<TokenIssueOut | null>(null);
  const [sent, setSent] = useState(false);
  const close = (): void => {
    if (attempt.busy) return;
    setIssued(null);
    onClose(sent);
  };
  return (
    <ActionDialog onClose={close}>
      {issued === null ? (
        <Form
          onSubmit={(event) => {
            event.preventDefault();
            setSent(true);
            attempt.run(async () => {
              setIssued(await createOwnToken(owner, label.trim(), expiryOf(expiry)));
            });
          }}
        >
          <Heading slot="title">{t("tokens.own.create")}</Heading>
          <TextField className="field" isRequired value={label} onChange={setLabel}>
            <Label>{t("tokens.name")}</Label>
            <Input autoComplete="off" />
            <Text slot="description">{t("tokens.own.nameHelp")}</Text>
            <FieldError />
          </TextField>
          <div className="field">
            <Choice
              label={t("tokens.own.expires")}
              value={expiry}
              options={expiryOptions(t, settings.data)}
              onChange={setExpiry}
            />
          </div>
          {expiry === "never" && <p>{t("tokens.own.neverHelp")}</p>}
          <div className="step-actions">
            <PendingButton type="submit" className="button button-primary" pending={attempt.busy}>
              {t("tokens.own.submit")}
            </PendingButton>
            <Button className="button" onPress={close} isDisabled={attempt.busy}>
              {t("dialog.cancel")}
            </Button>
          </div>
          <AttemptStatus attempt={attempt} waiting={t("common.working")} />
        </Form>
      ) : (
        <ShownOnce
          title={t("tokens.shown.title", { name: markedText(issued.name) })}
          value={issued.token}
          copyLabel={t("tokens.shown.copy")}
          onDone={close}
        >
          <p>
            {issued.expires_at === null
              ? t("tokens.shown.forever")
              : issued.expires_at !== undefined
                ? t("tokens.shown.until", { when: when(issued.expires_at) })
                : null}
          </p>
          <p>{t("tokens.shown.login")}</p>
          <CopyLine
            text={t("tokens.shown.command", { origin: window.location.origin })}
            copyLabel={t("tokens.copyCommand")}
          />
        </ShownOnce>
      )}
    </ActionDialog>
  );
}

/** The columns one's own tokens sort by, in the browser: they are read whole. */
const OWN_TOKEN_SORT: ListSortSpec<"name" | "state" | "created" | "lastUsed" | "expires"> = {
  fields: { name: "asc", state: "asc", created: "desc", lastUsed: "desc", expires: "asc" },
  natural: null,
  param: "tokens",
};

/**
 * Renders the panel "API tokens": the purpose, for a linked person until when the tokens work,
 * every token of the person's with its state and
 * Revoke on the live ones, and Create a token. After a token is made or revoked the list is read
 * again and the focus moves to the panel's heading.
 *
 * @param props - The person.
 * @param props.name - The person's own principal name.
 * @param props.account - The identity provider and the tokens' window, for a linked person.
 * @returns The panel.
 */
export function OwnTokensPanel({ name, account = null }: OwnTokensPanelProps): JSX.Element {
  const { t } = useTranslation();
  const when = useWhen();
  const sorting = useListSort(OWN_TOKEN_SORT);
  const heading = useId();
  // Expiry is judged at the time of the read, so a render never asks the clock.
  const load = useCallback(
    async () => ({ tokens: await listOwnTokens(name), now: Date.now() }),
    [name],
  );
  const tokens = useResource(load);
  const { target: headingRef, arm: armFocus } = useFocusAfter<HTMLHeadingElement>(tokens.data);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<TokenOut | null>(null);
  return (
    <section className="panel" aria-labelledby={heading}>
      <div className="page-head">
        <h2 id={heading} ref={headingRef} tabIndex={-1}>
          {t("tokens.own.title")}
        </h2>
        <Button
          className="button"
          onPress={() => {
            setCreating(true);
          }}
        >
          {t("tokens.own.create")}
        </Button>
      </div>
      <p className="page-purpose">{t("tokens.own.purpose")}</p>
      {account !== null && <TokenWindowLine account={account} />}
      <Loaded resource={tokens}>
        {({ tokens: found, now }) =>
          found.length === 0 ? (
            <p className="empty">{t("tokens.own.none")}</p>
          ) : (
            <div
              className="list-scroll own-tokens-scroll"
              role="region"
              aria-label={t("tokens.own.region")}
              // A scrolling region must be reachable by keyboard (WCAG 2.1.1), so it takes a tab stop.
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
              tabIndex={0}
            >
              <table className="list">
                <thead>
                  <tr>
                    <SortHeader {...sorting.header("name")}>{t("tokens.name")}</SortHeader>
                    <SortHeader {...sorting.header("state")}>{t("tokens.state")}</SortHeader>
                    <SortHeader {...sorting.header("created")}>{t("tokens.created")}</SortHeader>
                    <SortHeader {...sorting.header("lastUsed")}>{t("tokens.lastUsed")}</SortHeader>
                    <SortHeader {...sorting.header("expires")}>{t("tokens.expires")}</SortHeader>
                    <th scope="col">
                      <span className="visually-hidden">{t("list.actions")}</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {sortRows(inListOrder(found, now), sorting.sort, {
                    name: (token) => token.name,
                    // Active first going up, then the revoked, then the expired.
                    state: (token) =>
                      token.revoked_at !== null ? 1 : tokenEnded(token, now) ? 2 : 0,
                    created: (token) => token.created_at,
                    // Never used, or never expiring, sorts last.
                    lastUsed: (token) => token.last_used_at,
                    expires: (token) => token.expires_at,
                  }).map((token) => (
                    <tr key={token.key_id}>
                      <td>
                        <span className="row-name">
                          <VisibleText text={token.name} />
                        </span>
                      </td>
                      <td>
                        {token.revoked_at !== null
                          ? t("tokens.revokedAt", { when: when(token.revoked_at) })
                          : token.expires_at !== null && tokenEnded(token, now)
                            ? t("tokens.expiredAt", { when: when(token.expires_at) })
                            : t("tokens.active")}
                      </td>
                      <td>{when(token.created_at)}</td>
                      <td>
                        {token.last_used_at === null ? t("tokens.never") : when(token.last_used_at)}
                      </td>
                      <ExpiresCell token={token} />
                      <td>
                        {!tokenEnded(token, now) && (
                          <Button
                            className="button"
                            aria-label={t("tokens.revokeOwn", { name: markedText(token.name) })}
                            onPress={() => {
                              setRevoking(token);
                            }}
                          >
                            {t("tokens.revoke")}
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        }
      </Loaded>
      {tokens.data !== undefined && <ExceedsNote tokens={tokens.data.tokens} />}
      {creating && (
        <CreateTokenDialog
          owner={name}
          onClose={(sent) => {
            setCreating(false);
            if (sent) {
              armFocus();
              tokens.reload();
            }
          }}
        />
      )}
      {revoking !== null && (
        <ConfirmDialog
          title={t("tokens.confirm.title")}
          confirmLabel={t("tokens.confirm.action")}
          onConfirm={() => revokeToken(name, revoking.key_id)}
          onCancel={() => {
            setRevoking(null);
          }}
          onDone={() => {
            setRevoking(null);
            armFocus();
            tokens.reload();
          }}
        >
          <p>
            {t("tokens.confirm.personal", {
              name: markedText(revoking.name),
              owner: markedText(name),
            })}
          </p>
          <p>{t("tokens.confirm.effect")}</p>
          <p>{t("tokens.confirm.cascade")}</p>
        </ConfirmDialog>
      )}
    </section>
  );
}
