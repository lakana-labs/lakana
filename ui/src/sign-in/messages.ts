/**
 * The words for what went wrong while signing in: each names the cause and the next step.
 *
 * @packageDocumentation
 */
import type { TFunction } from "i18next";

import { ApiError } from "../api";
import { ProviderRedirect } from "../api/oidc";
import { markedText } from "../shell/VisibleText";

/** The browser's WebAuthn refusals the interface names, with the key of their sentence. */
const BROWSER_REFUSALS: Readonly<Record<string, string>> = {
  NotAllowedError: "passkey.cancelled",
  NotSupportedError: "passkey.unsupported",
  InvalidStateError: "passkey.duplicate",
  SecurityError: "passkey.wrongAddress",
};

/** The reasons a session ends that the interface has its own words for. */
const ENDED_REASONS = new Set([
  "idle",
  "lifetime",
  "sign_out",
  "sign_out_everywhere",
  "ended_by_admin",
  "replaced",
  "deactivated",
  "token_revoked",
  "token_window",
  "oidc_unlinked",
  "recovery",
  "passkey_copied",
  "passkey_removed",
  "reactivated",
]);

/**
 * Whether a step-up failed because the person's account has no passkey to touch.
 *
 * @param error - What was thrown.
 * @returns True for the server's 409 `no_passkey`.
 */
export function needsPasskey(error: unknown): boolean {
  return error instanceof ApiError && error.code === "no_passkey";
}

/**
 * Whether the server did not start a request because it is busy. Its status, 503, has other
 * causes too (storage or the audit log), so a screen that words those asks this first.
 *
 * @param error - What was thrown, or null.
 * @returns True for the server's 503 `server_busy`.
 */
export function serverBusy(error: unknown): boolean {
  return error instanceof ApiError && error.code === "server_busy";
}

/**
 * Names what went wrong: a passkey refusal of the browser, an unreachable or busy server, an account
 * without a passkey to touch, a browser on its way to the identity provider (the action is to
 * be done again on return), or the server's own sentence, which names the cause and the next
 * step. The server's sentence often names stored things (a repository, a table), so a hidden
 * character in it shows as a mark ({@link markedText}).
 *
 * @param t - The translation function.
 * @param error - What was thrown.
 * @returns The sentence to show.
 */
export function problemText(t: TFunction, error: unknown): string {
  if (error instanceof DOMException) {
    const key = Object.hasOwn(BROWSER_REFUSALS, error.name)
      ? BROWSER_REFUSALS[error.name]
      : undefined;
    return key === undefined ? t("passkey.failed", { name: error.name }) : t(key);
  }
  if (needsPasskey(error)) {
    return t("passkey.none");
  }
  if (error instanceof ProviderRedirect) {
    return t("errors.providerRedirect");
  }
  if (serverBusy(error)) {
    return t("errors.serverBusy");
  }
  if (error instanceof ApiError) {
    return error.code === "network_error" ? t("errors.unreachable") : markedText(error.detail);
  }
  return t("errors.unexpected");
}

/**
 * Says why the browser is signed out.
 *
 * @param t - The translation function.
 * @param error - What reading the session threw.
 * @returns The sentence, or undefined when the browser simply had no session.
 */
export function endedReason(t: TFunction, error: unknown): string | undefined {
  if (error instanceof ApiError && error.status === 401) {
    if (error.reason === undefined) {
      return undefined;
    }
    return ENDED_REASONS.has(error.reason)
      ? t(`session.ended.${error.reason}`)
      : markedText(error.detail);
  }
  return problemText(t, error);
}
