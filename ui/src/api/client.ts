/**
 * The one way the interface talks to the server: `fetch` with the browser's own session cookie,
 * the session's CSRF token on every request, and the server's refusals as {@link ApiError}.
 *
 * @remarks
 * The interface never holds an API token. The session cookie is `HttpOnly`, so script cannot
 * read it. The CSRF token is the session's second secret: the sign-in answers it once, and the
 * server refuses every cookie request without it, reads too. Cookies do not separate ports, so
 * another program on another `localhost` port receives the cookie; it cannot read this origin's
 * `localStorage`, where the token lives, so the cookie alone is worthless to it. `localStorage`
 * rather than `sessionStorage` keeps a new tab signed in. The token is removed at sign-out and
 * on a 401; when the browser blocks storage it is kept in memory for this tab only.
 * @packageDocumentation
 */

/** The `localStorage` key of the session's CSRF token, per origin (scheme, host and port). */
export const CSRF_STORAGE_KEY = "lakana.csrf";

/** The token when the browser refuses storage (a private window, blocked site data). */
let memoryToken: string | null = null;

/**
 * Reads the session's CSRF token.
 *
 * @returns The token, or null before a sign-in and after sign-out.
 */
function csrfToken(): string | null {
  try {
    return localStorage.getItem(CSRF_STORAGE_KEY) ?? memoryToken;
  } catch {
    return memoryToken;
  }
}

/** Options of a request. */
export interface RequestOptions {
  /**
   * A request the person did not start (a poll): the server does not count it as activity,
   * so it never keeps an idle session alive, and it never asks for a passkey touch.
   */
  readonly background?: boolean;
  /**
   * Lets the request finish after the page is gone (a reload or a closed tab), such as a cancel
   * sent on `pagehide`.
   */
  readonly keepalive?: boolean;
  /** Cancels the request when aborted, as a read the page no longer wants. */
  readonly signal?: AbortSignal | undefined;
  /**
   * The keys whose integers the answer carries as text, every digit kept: an Iceberg snapshot's
   * id is a 64-bit integer, which a JavaScript number would round, and a rounded id names no
   * snapshot.
   */
  readonly exactIntegers?: readonly string[];
  /**
   * The keys of maps whose integer values the answer carries as text, every digit kept: a map
   * of tables to the snapshot each read, whose keys are names and so cannot be listed.
   */
  readonly exactIntegerMaps?: readonly string[];
}

/** A download whose body stream broke before it ended, such as a connection cut in the middle. */
export class DownloadCut extends Error {
  /** Builds the error. */
  constructor() {
    super("The download's body stream broke.");
    this.name = "DownloadCut";
  }
}

/** A download whose body went on past the size the caller expects; the rest was not read. */
export class DownloadTooLong extends Error {
  /** Builds the error. */
  constructor() {
    super("The download's body is longer than expected.");
    this.name = "DownloadTooLong";
  }
}

/** A download the server answered with another kind of file than the one asked for. */
export class WrongFileType extends Error {
  /** Builds the error. */
  constructor() {
    super("The server sent a different kind of file than the one asked for.");
    this.name = "WrongFileType";
  }
}

/** A refusal or failure the server answered, with its cause and the next step. */
export class ApiError extends Error {
  /** The HTTP status; 0 when the server could not be reached. */
  readonly status: number;
  /**
   * The server's stable name of the refusal, such as `session_ended` or `step_up_required`: what
   * the interface tells refusals apart by. `network_error` when the server could not be reached,
   * `http_error` for an answer that names no code (a proxy's page) or is not JSON.
   */
  readonly code: string;
  /** The server's sentence: what went wrong and what to do next. */
  readonly detail: string;
  /**
   * Why a session ended (`idle`, `lifetime`, ...), on a 401 for an ended session; why a secret
   * may not be named or moved (`url_moves_bound_secret`, ...), on a 403 `secret_binding_refused`.
   */
  readonly reason: string | undefined;
  /** Why a link cannot be used (`used`, `expired`, `withdrawn`, `unknown`), on a 410. */
  readonly state: string | undefined;
  /** The request body's field the refusal concerns (such as `url`), where the server names one. */
  readonly field: string | undefined;

  /**
   * Builds the error.
   *
   * @param status - The HTTP status, or 0 without an answer.
   * @param code - The refusal's code.
   * @param detail - The server's sentence.
   * @param extra - `reason`, `state` and `field` when the server named them.
   * @param extra.reason - Why a session ended, or why a secret may not be named.
   * @param extra.state - Why a link cannot be used.
   * @param extra.field - The request body's field the refusal concerns.
   */
  constructor(
    status: number,
    code: string,
    detail: string,
    extra: {
      reason?: string | undefined;
      state?: string | undefined;
      field?: string | undefined;
    } = {},
  ) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.reason = extra.reason;
    this.state = extra.state;
    this.field = extra.field;
  }
}

/** How many pages without an entry may follow each other before a list counts as endless. */
const MOST_EMPTY_PAGES = 100;

/**
 * Guards one walk through the pages of a list against a list that never ends.
 *
 * @returns A function that takes the cursor and the number of entries of each page read, in
 *   turn, and gives the cursor to read next, null after the last page. It throws an
 *   {@link ApiError} when the server sends a cursor again, or page after page without an entry.
 */
export function pageWalk(): (nextCursor: string | null, entries: number) => string | null {
  const seen = new Set<string>();
  let empty = 0;
  return (nextCursor, entries) => {
    if (nextCursor === null) {
      return null;
    }
    empty = entries === 0 ? empty + 1 : 0;
    if (seen.has(nextCursor) || empty >= MOST_EMPTY_PAGES) {
      throw new ApiError(
        200,
        "http_error",
        seen.has(nextCursor)
          ? "The server sent the same page cursor twice, so the list would never end. Reload the page; if it happens again, upgrade the server."
          : `The server sent ${String(MOST_EMPTY_PAGES)} empty pages in a row, so the list might never end. Reload the page; if it happens again, upgrade the server.`,
      );
    }
    seen.add(nextCursor);
    return nextCursor;
  };
}

/**
 * Keeps the session's CSRF token for the requests that follow, in every tab of this origin, or
 * forgets it.
 *
 * @param token - The token a sign-in answered, or null after signing out.
 */
export function setCsrfToken(token: string | null): void {
  memoryToken = token;
  try {
    if (token === null) {
      localStorage.removeItem(CSRF_STORAGE_KEY);
    } else {
      localStorage.setItem(CSRF_STORAGE_KEY, token);
    }
  } catch {
    // Storage is blocked: the token stays in memory, for this tab only.
  }
}

/**
 * Forgets the token a refused request was sent with, unless another tab has stored a newer one
 * meanwhile (a fresh sign-in there must not be undone by an old tab's 401).
 *
 * @param sent - The token the request carried.
 */
function forgetToken(sent: string | null): void {
  if (sent !== null && csrfToken() === sent) {
    setCsrfToken(null);
  }
}

const unauthorizedListeners = new Set<(error: ApiError) => void>();

/**
 * Calls each listener in turn. One that throws is reported to the browser (as an uncaught error
 * would be) and the rest still run, so it neither stops the others nor replaces the error the
 * caller is about to throw.
 *
 * @template A - What the listeners are called with.
 * @param listeners - The listeners.
 * @param argument - What they are called with.
 */
function tellEach<A>(listeners: ReadonlySet<(argument: A) => void>, argument: A): void {
  for (const listener of [...listeners]) {
    try {
      listener(argument);
    } catch (error) {
      reportError(error);
    }
  }
}

/**
 * Listens for answers of 401: the session ended or the person is not signed in.
 *
 * @param listener - Called with the refusal.
 * @returns A function that stops listening.
 */
export function onUnauthorized(listener: (error: ApiError) => void): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

const sessionEndListeners = new Set<() => void>();

/**
 * Listens for the end of the session in this tab: a sign-out, a sign-out everywhere, or an
 * answer of 401. What one person may see and the page keeps (pictures, the SQL editor's catalog)
 * is forgotten here, so the next person to sign in in the same tab does not see it.
 *
 * @param listener - Called when the session ends.
 * @returns A function that stops listening.
 */
export function onSessionEnd(listener: () => void): () => void {
  sessionEndListeners.add(listener);
  return () => {
    sessionEndListeners.delete(listener);
  };
}

/** Tells the listeners of {@link onSessionEnd} that the session ended. */
function sessionEnded(): void {
  tellEach(sessionEndListeners, undefined);
}

/**
 * Forgets what the page kept for the person who was signed in, and keeps the CSRF token: for a
 * read of the session that answers another person (another tab signed them in, or a sign-in
 * link), whose token is the live one.
 */
export function forgetSessionData(): void {
  sessionEnded();
}

/**
 * The CSRF token requests carry now, for a caller that may later end the session it belongs to
 * ({@link endSessionOf}); it is never shown or sent anywhere else.
 *
 * @returns The token, or null.
 */
export function sessionToken(): string | null {
  return csrfToken();
}

/**
 * Ends a session in this tab that the page knows has ended (its absolute end passed): forgets
 * its CSRF token unless another tab has stored a newer one meanwhile, as a 401 does, and tells
 * {@link onSessionEnd}.
 *
 * @param sent - The token the session's requests carried.
 */
export function endSessionOf(sent: string | null): void {
  forgetToken(sent);
  sessionEnded();
}

/** Ends the session in this tab: forgets the CSRF token and tells {@link onSessionEnd}. */
export function endSession(): void {
  setCsrfToken(null);
  sessionEnded();
}

let stepUpCeremony: (() => Promise<void>) | null = null;

/** The step-up ceremony under way, shared by every request that waits for it. */
let stepUpUnderWay: Promise<void> | null = null;

/**
 * Runs the step-up ceremony, or joins the one under way, so actions that need a passkey touch
 * at the same time ask the person once.
 *
 * @param ceremony - The step-up ceremony.
 * @returns When the touch is done.
 */
function sharedStepUp(ceremony: () => Promise<void>): Promise<void> {
  stepUpUnderWay ??= ceremony().finally(() => {
    stepUpUnderWay = null;
  });
  return stepUpUnderWay;
}

/**
 * Sets the passkey touch that {@link api}.request runs when an action needs a fresh one.
 *
 * @param ceremony - The step-up ceremony.
 */
export function setStepUp(ceremony: () => Promise<void>): void {
  stepUpCeremony = ceremony;
  stepUpUnderWay = null;
}

/**
 * Runs the step-up ceremony now, or joins the one under way; nothing before a ceremony is set.
 *
 * @returns When the touch is done.
 */
export async function stepUpNow(): Promise<void> {
  if (stepUpCeremony !== null) {
    await sharedStepUp(stepUpCeremony);
  }
}

/** The body of a refusal, as far as the interface reads it. */
interface ErrorBody {
  /** The sentence: what went wrong and what to do next. */
  readonly detail?: unknown;
  /** Why a session ended. */
  readonly reason?: unknown;
  /** Why a link cannot be used. */
  readonly state?: unknown;
  /** The request body's field the refusal concerns. */
  readonly field?: unknown;
  /** The refusal's code. */
  readonly code?: unknown;
}

/**
 * The text of a field when it is a string.
 *
 * @param value - The field.
 * @returns The string, or undefined.
 */
function text(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/**
 * Reads a refusal into an {@link ApiError}.
 *
 * @param response - The answer with a status of 400 or more.
 * @returns The error.
 */
async function refusal(response: Response): Promise<ApiError> {
  let body: ErrorBody = {};
  try {
    body = (await response.json()) as ErrorBody;
  } catch {
    body = {};
  }
  const detail =
    text(body.detail) ?? `The server answered ${String(response.status)} ${response.statusText}.`;
  return new ApiError(response.status, text(body.code) ?? "http_error", detail, {
    reason: text(body.reason),
    state: text(body.state),
    field: text(body.field),
  });
}

/** What one exchange with the server sends besides its method and path. */
interface Exchange {
  /** The media type the answer should have. */
  readonly accept: string;
  /** The body, already encoded, if any. */
  readonly body?: BodyInit | undefined;
  /** The body's media type. */
  readonly contentType?: string | undefined;
  /** The browser cache mode, when the default would show a stale answer. */
  readonly cache?: RequestCache | undefined;
}

/**
 * Sends one request with the session's CSRF token and reads a refusal into an {@link ApiError}.
 *
 * @param method - The HTTP method.
 * @param path - The path under the server.
 * @param exchange - The answer's media type and the body.
 * @param options - Whether the request is a background poll.
 * @returns The answer, with a status below 400.
 * @throws {ApiError} for a refusal or an unreachable server.
 */
async function exchangeWith(
  method: string,
  path: string,
  exchange: Exchange,
  options: RequestOptions,
): Promise<Response> {
  const headers = new Headers({ Accept: exchange.accept });
  if (exchange.contentType !== undefined) {
    headers.set("Content-Type", exchange.contentType);
  }
  const token = csrfToken();
  if (token !== null) {
    headers.set("X-Lakana-CSRF", token);
  }
  if (options.background === true) {
    headers.set("X-Lakana-Background", "1");
  }
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      ...(exchange.body === undefined ? {} : { body: exchange.body }),
      ...(exchange.cache === undefined ? {} : { cache: exchange.cache }),
      ...(options.keepalive === true ? { keepalive: true } : {}),
      signal: options.signal ?? null,
    });
  } catch {
    throw new ApiError(0, "network_error", "The server could not be reached.");
  }
  if (!response.ok) {
    const error = await refusal(response);
    if (error.status === 401) {
      forgetToken(token);
      tellEach(unauthorizedListeners, error);
      sessionEnded();
    }
    throw error;
  }
  return response;
}

/**
 * Sends one request to the server, without a step-up retry.
 *
 * @template T - The JSON the route answers.
 * @param method - The HTTP method.
 * @param path - The path under the server, such as `/api/v1/sign-in/session`.
 * @param body - The JSON body, if any.
 * @param options - Whether the request is a background poll.
 * @returns The parsed answer; undefined for 204.
 * @throws {ApiError} for a refusal or an unreachable server.
 */
export async function send<T>(
  method: string,
  path: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<T> {
  const response = await exchangeWith(
    method,
    path,
    body === undefined
      ? { accept: "application/json" }
      : { accept: "application/json", body: JSON.stringify(body), contentType: "application/json" },
    options,
  );
  return json<T>(response, options.exactIntegers, options.exactIntegerMaps);
}

/**
 * The JSON text with the integer values of the given keys turned into strings. A key's name
 * followed by `:` outside a string can only be a key, since a quote inside a string is escaped.
 *
 * @param text - The JSON text.
 * @param keys - The keys whose integers to keep whole: names of letters, digits and `_`.
 * @returns The text to parse.
 */
function integersAsText(text: string, keys: readonly string[]): string {
  if (keys.length === 0) {
    return text;
  }
  return text.replace(
    new RegExp(`("(?:${keys.join("|")})"\\s*:\\s*)(-?\\d+)(?![\\d.eE])`, "g"),
    '$1"$2"',
  );
}

/**
 * The JSON text with the integer values of the given keys' maps turned into strings: a key's
 * object, one level deep, where each value that is an integer is quoted. Strings are read whole,
 * escapes and all, so a key or a value that holds `{`, `:` or `"` changes nothing.
 *
 * @param text - The JSON text.
 * @param keys - The keys whose maps to keep whole.
 * @returns The text to parse.
 */
function mapIntegersAsText(text: string, keys: readonly string[]): string {
  if (keys.length === 0) {
    return text;
  }
  const out: string[] = [];
  // For each open object or array: whether it is one of the maps to keep whole.
  const open: boolean[] = [];
  let lastString: string | null = null;
  let valueOf: string | null = null;
  let index = 0;
  while (index < text.length) {
    const char = text.charAt(index);
    if (char === '"') {
      let end = index + 1;
      while (end < text.length && text.charAt(end) !== '"') {
        end += text.charAt(end) === "\\" ? 2 : 1;
      }
      lastString = text.slice(index + 1, end);
      out.push(text.slice(index, end + 1));
      index = end + 1;
      continue;
    }
    if (char === ":") {
      valueOf = lastString;
    } else if (char === "{" || char === "[") {
      open.push(char === "{" && valueOf !== null && keys.includes(valueOf));
      valueOf = null;
    } else if (char === "}" || char === "]") {
      open.pop();
    } else if (char === ",") {
      valueOf = null;
    } else if (char === "-" || (char >= "0" && char <= "9")) {
      // A JSON number runs on in these characters; what follows it (`,`, `}`, `]`, a space) never
      // is one of them.
      let end = index + 1;
      while (end < text.length && /[\d.eE+-]/u.test(text.charAt(end))) {
        end += 1;
      }
      const number = text.slice(index, end);
      const whole = !/[.eE]/u.test(number);
      out.push(whole && valueOf !== null && open.at(-1) === true ? `"${number}"` : number);
      index += number.length;
      continue;
    }
    out.push(char);
    index += 1;
  }
  return out.join("");
}

/**
 * Reads a JSON answer.
 *
 * @template T - The JSON the route answers.
 * @param response - The answer, with a status below 400.
 * @param exactIntegers - The keys whose integers to keep whole, as text.
 * @param exactIntegerMaps - The keys whose maps' integer values to keep whole, as text.
 * @returns The parsed answer; undefined for 204.
 * @throws {ApiError} when the answer is not JSON.
 */
async function json<T>(
  response: Response,
  exactIntegers: readonly string[] = [],
  exactIntegerMaps: readonly string[] = [],
): Promise<T> {
  if (response.status === 204) {
    return undefined as T;
  }
  try {
    const text = mapIntegersAsText(await response.text(), exactIntegerMaps);
    return JSON.parse(integersAsText(text, exactIntegers)) as T;
  } catch {
    throw new ApiError(
      response.status,
      "http_error",
      `The server answered ${String(response.status)} with something that is not JSON.`,
    );
  }
}

/**
 * Whether an error is the server asking for a fresh passkey touch.
 *
 * @param error - What a request threw.
 * @returns True for 403 `step_up_required`.
 */
function needsStepUp(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403 && error.code === "step_up_required";
}

/**
 * One page of a list.
 *
 * @template T - One entry of the list.
 */
interface ListPage<T> {
  /** The entries of the page. */
  readonly items: readonly T[];
  /** The cursor of the next page; null on the last. */
  readonly nextCursor: string | null;
}

/** The most entries the server puts on one page of a list. */
const LONGEST_PAGE = 1000;

/** The interface's way into the REST API. */
export const api = {
  /**
   * Sends a request. When the action needs a fresh passkey touch (403 `step_up_required`), runs
   * the step-up ceremony (one for all requests waiting at once) and sends the request once
   * more; a background request never asks.
   *
   * @template T - The JSON the route answers.
   * @param method - The HTTP method.
   * @param path - The path under the server.
   * @param body - The JSON body, if any.
   * @param options - Whether the request is a background poll.
   * @returns The parsed answer; undefined for 204.
   * @throws {ApiError} for a refusal, after at most one step-up.
   */
  async request<T>(
    method: string,
    path: string,
    body?: unknown,
    options: RequestOptions = {},
  ): Promise<T> {
    try {
      return await send<T>(method, path, body, options);
    } catch (error) {
      if (!needsStepUp(error) || options.background === true || stepUpCeremony === null) {
        throw error;
      }
      await sharedStepUp(stepUpCeremony);
      return send<T>(method, path, body, options);
    }
  },

  /**
   * Reads one page of a list. A read of a list never asks for a passkey touch, so there is no
   * step-up retry.
   *
   * @template T - One entry of the list.
   * @param path - The path under the server, with its query.
   * @param options - Whether the read is a background poll; no by default.
   * @returns The entries of the page, and the cursor of the next one, null on the last.
   * @throws {ApiError} for a refusal or an unreachable server.
   */
  async page<T>(path: string, options: RequestOptions = {}): Promise<ListPage<T>> {
    const page = await send<{ readonly items: readonly T[]; readonly next_cursor: string | null }>(
      "GET",
      path,
      undefined,
      options,
    );
    return { items: page.items, nextCursor: page.next_cursor };
  },

  /**
   * Reads a list to its end, for a screen that shows or searches all of it: a first page as
   * long as the server likes, then the longest ones.
   *
   * @template T - One entry of the list.
   * @param path - The path under the server, with its query but no `limit` or `cursor`.
   * @param options - Whether the reads are a background poll; no by default.
   * @returns Every entry, in the server's order.
   * @throws {ApiError} for a refusal, an unreachable server, or a list that would never end.
   */
  async every<T>(path: string, options: RequestOptions = {}): Promise<readonly T[]> {
    const first = await api.page<T>(path, options);
    const items = [...first.items];
    const walk = pageWalk();
    let cursor = walk(first.nextCursor, first.items.length);
    const more = path.includes("?") ? "&" : "?";
    while (cursor !== null) {
      // Each page starts where the one before it ended.
      const page: ListPage<T> = await api.page<T>(
        `${path}${more}limit=${String(LONGEST_PAGE)}&cursor=${encodeURIComponent(cursor)}`,
        options,
      );
      items.push(...page.items);
      cursor = walk(page.nextCursor, page.items.length);
    }
    return items;
  },

  /**
   * Sends a file as the body, such as a profile picture; no route that takes one asks for a
   * passkey touch, so there is no step-up retry.
   *
   * @template T - The JSON the route answers.
   * @param method - The HTTP method.
   * @param path - The path under the server.
   * @param body - The file.
   * @param contentType - The file's media type, such as `image/png`.
   * @returns The parsed answer.
   * @throws {ApiError} for a refusal or an unreachable server.
   */
  async upload<T>(method: string, path: string, body: Blob, contentType: string): Promise<T> {
    return json<T>(
      await exchangeWith(method, path, { accept: "application/json", body, contentType }, {}),
    );
  },

  /**
   * Reads a file, such as a profile picture. An `<img>` pointing at the API would carry no
   * CSRF token and be refused, so the interface reads the file here and shows it from an object
   * URL. A background request: showing a picture is not the person acting. A replaced file keeps
   * its path, so the browser asks the server before reusing a cached copy (`no-cache`); an
   * unchanged one costs a 304.
   *
   * @param path - The path under the server.
   * @returns The file.
   * @throws {ApiError} for a refusal or an unreachable server.
   */
  async blob(path: string): Promise<Blob> {
    const response = await exchangeWith(
      "GET",
      path,
      { accept: "image/*", cache: "no-cache" },
      { background: true },
    );
    return response.blob();
  },

  /**
   * Reads a file the person asked to download, such as one file of an artifact version. A link
   * to the API would carry no CSRF token and be refused, so the interface reads the file here and
   * saves it from an object URL. Not a background request: the person acts. A read never asks
   * for a passkey touch, so there is no step-up retry. The body is read as a stream and no
   * further than `limit` bytes: a server or a proxy that sends more is not read to the end.
   *
   * @param path - The path under the server.
   * @param limit - The most bytes the file may have, such as the size its manifest records.
   * @param accept - The media type asked for, sent as `Accept`; the answer's `Content-Type` must
   *   start with it.
   * @returns The file.
   * @throws {ApiError} for a refusal or an unreachable server.
   * @throws {WrongFileType} when the answer's `Content-Type` does not start with `accept`.
   * @throws {DownloadCut} when the body's stream breaks before it ends.
   * @throws {DownloadTooLong} when the body passes `limit`; the rest is cancelled unread.
   */
  async download(path: string, limit: number, accept = "application/octet-stream"): Promise<Blob> {
    const response = await exchangeWith("GET", path, { accept }, {});
    // The type first: an answer without a body (a 204 or 205) is no empty file of that type.
    if (!(response.headers.get("Content-Type") ?? "").startsWith(accept)) {
      await response.body?.cancel();
      throw new WrongFileType();
    }
    if (response.body === null) {
      return new Blob([]);
    }
    const reader = response.body.getReader();
    const chunks: Uint8Array<ArrayBuffer>[] = [];
    let size = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          return new Blob(chunks);
        }
        size += value.byteLength;
        if (size > limit) {
          await reader.cancel();
          throw new DownloadTooLong();
        }
        chunks.push(value);
      }
    } catch (error) {
      // A cut connection breaks the stream with a TypeError; nothing else is read here.
      throw error instanceof TypeError ? new DownloadCut() : error;
    }
  },
};
