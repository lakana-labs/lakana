/**
 * A fake Lakana server for tests: `fetch` answers from a table of routes and records every
 * request, so a test can assert what the interface sent.
 *
 * @packageDocumentation
 */
import { vi } from "vitest";

/** One request the interface sent. */
interface SentRequest {
  /** The method, upper case. */
  readonly method: string;
  /** The path with its query. */
  readonly path: string;
  /** The request headers, names in lower case. */
  readonly headers: Record<string, string>;
  /** The parsed JSON body, or undefined without one. */
  readonly body: unknown;
  /** A body that is not text (an uploaded file), as sent. */
  readonly raw?: unknown;
  /** The request's cache mode, when one was set. */
  readonly cache?: RequestCache;
  /** Whether the request outlives the page, when set. */
  readonly keepalive?: boolean;
  /** The signal that cancels the request, when set. */
  readonly signal?: AbortSignal;
}

/** What a route answers: a status and an optional JSON body, or a file. */
export interface FakeAnswer {
  /** The status code. */
  readonly status: number;
  /**
   * The JSON body. An array is a page of a list and is sent as one, `{items, next_cursor}`: no
   * route of the API answers a bare array.
   */
  readonly body?: unknown;
  /** The cursor of the next page of an array body; the last page without one. */
  readonly next?: string | undefined;
  /** A file to answer instead of JSON, such as a picture. */
  readonly blob?: Blob;
  /** Response headers, such as `Retry-After`. */
  readonly headers?: Record<string, string>;
}

/** What a busy server answers: 503, a status that storage and the audit log use too. */
export const BUSY_ANSWER: FakeAnswer = {
  status: 503,
  body: { detail: "The server is busy: this request waited 10 s.", code: "server_busy" },
};

/** What the interface says then. */
export const BUSY_WORDS =
  "The server is busy, so nothing was done. Wait a few seconds, then try again.";

/** A route's answer, fixed or computed from the request. */
export type FakeRoute = FakeAnswer | ((request: SentRequest) => FakeAnswer | Promise<FakeAnswer>);

/** The fake server a test drives. */
export interface FakeServer {
  /** Every request, in order. */
  readonly sent: SentRequest[];
  /** Adds or replaces routes, keyed `"METHOD /path"`. */
  readonly route: (routes: Record<string, FakeRoute>) => void;
}

/** The session of a signed-in administrator, as `GET /api/v1/sign-in/session` answers it. */
export const ADMIN_SESSION = {
  name: "admin",
  display_name: null,
  type: "USER",
  via: "passkey",
  step_up_until: null,
  needs_passkey: false,
  offer_passkey: false,
  absolute_expires_at: "2026-11-15T10:00:00Z",
};

/**
 * What `GET /api/v1/whoami` answers about a person.
 *
 * @param name - The principal name.
 * @param admin - Whether the person holds the ADMIN role on the instance.
 * @param hasAccess - Whether the person has any grant at all.
 * @param mayDeploy - Whether the person may deploy in at least one environment.
 * @param secretEnvironments - The environments where the person manages secrets.
 * @param managePolicy - Whether the person manages row filters and column masks on the instance.
 * @param more - What else whoami says.
 * @param more.readsEnvironments - Whether the person reads an environment; an administrator's
 *   default.
 * @param more.instanceActions - What the person may do on the instance; an administrator's default
 *   names `MANAGE_ENVIRONMENT` and `MANAGE_REPOSITORY`, anyone else's nothing.
 * @param more.managedEnvironments - The environments the person manages; an administrator's
 *   default names `dev` and `prod`, anyone else's none.
 * @returns The body.
 */
export function whoami(
  name: string,
  admin: boolean,
  hasAccess = admin,
  mayDeploy = admin,
  secretEnvironments: readonly string[] = [],
  managePolicy = admin,
  more: {
    readonly readsEnvironments?: boolean;
    readonly instanceActions?: readonly string[];
    readonly managedEnvironments?: readonly string[];
  } = {},
): unknown {
  return {
    name,
    type: "USER",
    task_token: null,
    ci_token: null,
    language: null,
    admin,
    has_access: hasAccess,
    may_deploy: mayDeploy,
    secret_environments: secretEnvironments,
    manage_policy: managePolicy,
    reads_environments: more.readsEnvironments ?? admin,
    instance_actions:
      more.instanceActions ?? (admin ? ["MANAGE_ENVIRONMENT", "MANAGE_REPOSITORY"] : []),
    managed_environments: more.managedEnvironments ?? (admin ? ["dev", "prod"] : []),
    picture: null,
  };
}

/**
 * Reads a request's headers into a plain object.
 *
 * @param init - The init `fetch` was called with.
 * @returns The headers, names in lower case.
 */
function headersOf(init: RequestInit | undefined): Record<string, string> {
  const result: Record<string, string> = {};
  new Headers(init?.headers).forEach((value, name) => {
    result[name] = value;
  });
  return result;
}

/**
 * The session read `guarded` sends before a write the server guards with step-up: a touch that
 * lasts another 10 minutes, so the write goes at once. A test about the touch or the session
 * answers the route itself.
 *
 * @returns The answer.
 */
function freshTouch(): FakeAnswer {
  return { status: 200, body: { step_up_until: new Date(Date.now() + 600_000).toISOString() } };
}

/**
 * Replaces `fetch` with the fake server. Unknown routes answer 404 with a body that names them;
 * the session's read answers a fresh touch unless the test routes it ({@link freshTouch}).
 *
 * @param routes - The routes to start with.
 * @returns The server.
 */
export function fakeServer(routes: Record<string, FakeRoute> = {}): FakeServer {
  const table = new Map<string, FakeRoute>([
    ["GET /api/v1/sign-in/session", freshTouch],
    ...Object.entries(routes),
  ]);
  const sent: SentRequest[] = [];
  const fetchStub = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url,
      "http://localhost",
    );
    const text = typeof init?.body === "string" ? init.body : undefined;
    const request: SentRequest = {
      method: (init?.method ?? "GET").toUpperCase(),
      path: url.pathname + url.search,
      headers: headersOf(init),
      body: text === undefined ? undefined : JSON.parse(text),
      ...(init?.body instanceof Blob ? { raw: init.body } : {}),
      ...(init?.cache === undefined ? {} : { cache: init.cache }),
      ...(init?.keepalive === undefined ? {} : { keepalive: init.keepalive }),
      ...(init?.signal == null ? {} : { signal: init.signal }),
    };
    sent.push(request);
    const handler = table.get(`${request.method} ${decodeURIComponent(url.pathname)}`);
    const answer =
      handler === undefined
        ? { status: 404, body: { detail: `no fake route ${request.method} ${url.pathname}` } }
        : typeof handler === "function"
          ? await handler(request)
          : handler;
    if (answer.status === 204) {
      return new Response(null, { status: 204 });
    }
    if (answer.blob !== undefined) {
      // As bytes: the fetch of Node does not read a Blob of jsdom.
      return new Response(await answer.blob.arrayBuffer(), {
        status: answer.status,
        headers: { "Content-Type": answer.blob.type || "application/octet-stream" },
      });
    }
    const body = Array.isArray(answer.body)
      ? { items: answer.body as unknown[], next_cursor: answer.next ?? null }
      : (answer.body ?? null);
    return new Response(JSON.stringify(body), {
      status: answer.status,
      headers: { "Content-Type": "application/json", ...answer.headers },
    });
  });
  vi.stubGlobal("fetch", fetchStub);
  return {
    sent,
    route: (more) => {
      for (const [key, value] of Object.entries(more)) {
        table.set(key, value);
      }
    },
  };
}

/**
 * The requests a test sent but the session reads `guarded` sends before a step-up write: for a
 * test about the write itself.
 *
 * @param server - The fake server.
 * @returns The other requests, in order.
 */
export function withoutSessionReads(server: FakeServer): SentRequest[] {
  return server.sent.filter(
    (request) => !(request.method === "GET" && request.path === "/api/v1/sign-in/session"),
  );
}
