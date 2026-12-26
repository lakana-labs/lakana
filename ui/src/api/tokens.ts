/**
 * Personal tokens and task tokens: one's own, and everyone's for an administrator.
 *
 * @remarks
 * Creating a personal token needs a fresh passkey touch, asked for before the request
 * (`guarded`). Revoking a personal or a task token removes access, so it needs none.
 * @packageDocumentation
 */
import { api } from "./client";
import type { CursorPage } from "./manage";
import { type ListSortChoice, setSort } from "./sorting";
import { guarded } from "./stepUpFirst";

/** A personal token, as the token lists answer it; never its secret. */
export interface TokenOut {
  /** The token's key id. */
  readonly key_id: string;
  /** The name its owner gave it. */
  readonly name: string;
  /** Its owner's principal name. */
  readonly owner: string;
  /** When it was made. */
  readonly created_at: string;
  /** When it was last used, to about a minute; null when the server has no use recorded, which is no proof that it was not used. */
  readonly last_used_at: string | null;
  /** When it stops working; null for never. */
  readonly expires_at: string | null;
  /** When it was revoked; null while it was not. */
  readonly revoked_at: string | null;
  /**
   * Whether the working token lives longer than the instance's token policy would let a new one;
   * absent from a server older than #517.
   */
  readonly exceeds_policy?: boolean;
}

/** One of one's own tokens that stops working within seven days, as whoami names it. */
export interface ExpiringTokenOut {
  /** The token's key id. */
  readonly key_id: string;
  /** Its name. */
  readonly name: string;
  /** When it stops working. */
  readonly expires_at: string;
}

/** How long a new token works: the instance's default, a number of days, or never. */
export type TokenExpiry = "default" | "never" | number;

/** A personal token just made: the only answer that holds the token itself. */
export interface TokenIssueOut {
  /** The token's key id. */
  readonly key_id: string;
  /** Its name. */
  readonly name: string;
  /** The token, shown once and never kept. */
  readonly token: string;
  /** When it stops working; null for never, absent from a server older than #517. */
  readonly expires_at?: string | null;
}

/** A live task token, as `GET /api/v1/task-tokens` lists it; never its secret. */
export interface TaskTokenOut {
  /** The token's key id. */
  readonly key_id: string;
  /** The principal it acts as. */
  readonly principal: string;
  /** The environment it is bound to. */
  readonly environment: string;
  /** The asset patterns it may write. */
  readonly asset_scope: readonly string[];
  /** When it was minted. */
  readonly issued_at: string;
  /** When it stops working. */
  readonly expires_at: string;
  /** The run it was minted for; null for one minted by hand. */
  readonly run_id: string | null;
  /** The job of that run; null without one. */
  readonly job: string | null;
  /** The asset it was minted for; null without one. */
  readonly asset: string | null;
}

/** How many tokens a page of either list holds. */
const TOKENS_PAGE = 50;

/**
 * The API path of a principal's tokens, or of one of them.
 *
 * @param owner - The principal's name.
 * @param keyId - The token's key id, for one token.
 * @returns The path.
 */
function tokensApiPath(owner: string, keyId?: string): string {
  const base = `/api/v1/principals/${encodeURIComponent(owner)}/tokens`;
  return keyId === undefined ? base : `${base}/${encodeURIComponent(keyId)}`;
}

/**
 * The query of a page: the filter when given, the page size and the cursor.
 *
 * @param filter - The filter's name and value; a null value leaves it out.
 * @param cursor - The cursor of the page; null for the first.
 * @param sort - The sort; null for the newest first.
 * @returns The query, without its `?`.
 */
function pageQuery(
  filter: readonly [string, string | null],
  cursor: string | null,
  sort: ListSortChoice | null,
): string {
  const params = new URLSearchParams();
  const [name, value] = filter;
  if (value !== null) {
    params.set(name, value);
  }
  params.set("limit", String(TOKENS_PAGE));
  setSort(params, sort);
  if (cursor !== null) {
    params.set("cursor", cursor);
  }
  return params.toString();
}

/**
 * Lists a person's own tokens, live and ended.
 *
 * @param name - The person's own principal name.
 * @returns Every token of theirs.
 * @throws {ApiError} for a refusal.
 */
export function listOwnTokens(name: string): Promise<readonly TokenOut[]> {
  return api.every<TokenOut>(tokensApiPath(name));
}

/**
 * Makes a personal token for oneself, after the passkey touch.
 *
 * @param name - The person's own principal name.
 * @param label - The token's name.
 * @param expiry - How long it works; the instance's default when left out.
 * @returns The token, the only time it is shown.
 * @throws {ApiError} for a refusal, such as 409 for a name already taken, or 422 for an expiry
 *   past the instance's maximum.
 */
export function createOwnToken(
  name: string,
  label: string,
  expiry: TokenExpiry = "default",
): Promise<TokenIssueOut> {
  const body =
    expiry === "default"
      ? { name: label }
      : expiry === "never"
        ? { name: label, no_expiry: true }
        : { name: label, expires_in_days: expiry };
  return guarded<TokenIssueOut>("POST", tokensApiPath(name), body);
}

/**
 * Revokes a personal token; it stops working at once.
 *
 * @param owner - The token's owner.
 * @param keyId - The token's key id.
 * @throws {ApiError} for a refusal, such as 404 for a token that is gone.
 */
export async function revokeToken(owner: string, keyId: string): Promise<void> {
  await api.request("DELETE", tokensApiPath(owner, keyId));
}

/**
 * Lists one page of everyone's live personal tokens, newest first.
 *
 * @param owner - Only this principal's; null for everyone's.
 * @param cursor - The cursor of the page; null for the first.
 * @param sort - The sort; null for the newest first.
 * @returns The page and the cursor of the next one.
 * @throws {ApiError} for a refusal, such as 404 for an unknown owner.
 */
export async function listAllTokens(
  owner: string | null,
  cursor: string | null,
  sort: ListSortChoice | null = null,
): Promise<CursorPage<TokenOut>> {
  const page = await api.page<TokenOut>(
    `/api/v1/tokens?${pageQuery(["owner", owner], cursor, sort)}`,
  );
  return { items: page.items, nextCursor: page.nextCursor };
}

/**
 * Lists one page of the live task tokens, newest first.
 *
 * @param environment - Only this environment's; null for every environment's.
 * @param cursor - The cursor of the page; null for the first.
 * @param sort - The sort; null for the newest first.
 * @returns The page and the cursor of the next one.
 * @throws {ApiError} for a refusal.
 */
export async function listTaskTokens(
  environment: string | null,
  cursor: string | null,
  sort: ListSortChoice | null = null,
): Promise<CursorPage<TaskTokenOut>> {
  const page = await api.page<TaskTokenOut>(
    `/api/v1/task-tokens?${pageQuery(["environment", environment], cursor, sort)}`,
  );
  return { items: page.items, nextCursor: page.nextCursor };
}

/**
 * Revokes a task token; it stops working at once.
 *
 * @param keyId - The token's key id.
 * @throws {ApiError} for a refusal, such as 404 for a token that is gone.
 */
export async function revokeTaskToken(keyId: string): Promise<void> {
  await api.request("DELETE", `/api/v1/task-tokens/${encodeURIComponent(keyId)}`);
}
