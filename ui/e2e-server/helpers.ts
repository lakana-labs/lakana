/**
 * Helpers for the end-to-end tests against a real lakana-server: links minted with the
 * operator's bootstrap token, and a virtual authenticator.
 *
 * @packageDocumentation
 */
import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";

import {
  type APIRequestContext,
  type APIResponse,
  type Browser,
  type BrowserContext,
  type CDPSession,
  expect,
  type Page,
  test,
} from "@playwright/test";

import { runAxe } from "../e2e/axe";
import serverConfig from "../playwright.server.config";
import { CSRF_STORAGE_KEY } from "../src/api/client";

/** The bootstrap administrator's token, as `playwright.server.config.ts` fixes it. */
const BOOTSTRAP_TOKEN = "lakana_pat_e2ekey_e2esecret";

/** The origin the e2e server answers on, as `playwright.server.config.ts` fixes it. */
export const ORIGIN = "http://localhost:4174";

/**
 * Opens a browser that has never visited the server.
 *
 * @param browser - The browser.
 * @returns A page of a fresh context.
 */
export async function freshPage(browser: Browser): Promise<Page> {
  const context = await browser.newContext({ baseURL: ORIGIN });
  return context.newPage();
}

/**
 * Runs axe over the page with the WCAG 2.2 AA tags.
 *
 * @param page - The page to check.
 * @returns The violations, each with the elements it found.
 */
export async function violations(page: Page): Promise<string[]> {
  const results = await runAxe(page);
  return results.violations.map(
    (violation) =>
      `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`,
  );
}

/**
 * Throws with the answer's status and body unless it succeeded.
 *
 * @param what - The request, as the error names it.
 * @param response - The answer.
 */
async function ensureOk(what: string, response: APIResponse): Promise<void> {
  if (!response.ok()) {
    throw new Error(`${what} answered ${String(response.status())}: ${await response.text()}`);
  }
}

/**
 * Asks the API as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param path - The API path.
 * @param body - The JSON body, if any.
 * @returns The answer's JSON.
 */
async function ask(request: APIRequestContext, path: string, body?: object): Promise<string> {
  const response = await request.post(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
    ...(body === undefined ? {} : { data: body }),
  });
  await ensureOk(`POST ${path}`, response);
  return ((await response.json()) as { url: string }).url;
}

/**
 * Mints the link that signs the first administrator in. It works once, and only while the
 * administrator has no passkey.
 *
 * @param request - The request context.
 * @returns The link, with its secret after the `#`.
 */
export function setupLink(request: APIRequestContext): Promise<string> {
  return ask(request, "/api/v1/sign-in/setup-link");
}

/**
 * Mints the local sign-in link `lakana server start --local` opens: the first administrator's,
 * with their own token. It works once, for 60 seconds, and only offers a passkey.
 *
 * @param request - The request context.
 * @returns The link, with its secret after the `#`.
 */
export function localLink(request: APIRequestContext): Promise<string> {
  return ask(request, "/api/v1/sign-in/local-link");
}

/**
 * Mints an invite for a new person.
 *
 * @param request - The request context.
 * @param name - The name the person signs up as; unique in the run.
 * @returns The link, with its secret after the `#`.
 */
export function inviteLink(request: APIRequestContext, name: string): Promise<string> {
  return ask(request, "/api/v1/invites", { name });
}

/** What the web interface remembers for a person, as `/interface-state` answers it. */
export interface InterfaceState {
  /** Whether they saw the tour. */
  readonly tour_seen: boolean;
  /** Whether they hid Get started. */
  readonly get_started_hidden: boolean;
  /** The last update note they saw (a release version), if any. */
  readonly update_note_seen: string | null;
}

/**
 * Reads, and with `change` first changes, the bootstrap administrator's interface state, so
 * each test starts from the state it needs whatever ran before it. Only the administrator's:
 * the bootstrap token is theirs, and a person changes only their own.
 *
 * @param request - The request context.
 * @param change - The fields to change; without it, the state is only read.
 * @returns The state afterwards.
 */
export async function interfaceState(
  request: APIRequestContext,
  change?: Partial<InterfaceState>,
): Promise<InterfaceState> {
  const path = "/api/v1/principals/admin/interface-state";
  const headers = { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` };
  const response =
    change === undefined
      ? await request.get(path, { headers })
      : await request.patch(path, { headers, data: change });
  await ensureOk("interface-state", response);
  return (await response.json()) as InterfaceState;
}

/**
 * Records that the bootstrap administrator saw the tour, so the welcome does not open in a test
 * about something else.
 *
 * @param request - The request context.
 */
export async function skipTheTour(request: APIRequestContext): Promise<void> {
  await interfaceState(request, { tour_seen: true });
}

/**
 * Gives an invited person the ADMIN role on the instance, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param name - The person.
 */
export async function makeAdministrator(request: APIRequestContext, name: string): Promise<void> {
  const response = await request.post("/api/v1/grants", {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
    data: { principal: name, role: "ADMIN", kind: "INSTANCE" },
  });
  await ensureOk("POST /api/v1/grants", response);
}

/**
 * Gives a person a role on an environment, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param principal - The person.
 * @param role - The role, such as `VIEWER`.
 * @param environment - The environment.
 */
export async function grantRole(
  request: APIRequestContext,
  principal: string,
  role: string,
  environment: string,
): Promise<void> {
  await create(request, "/api/v1/grants", { principal, role, kind: "ENVIRONMENT", environment });
}

/**
 * Signs the bootstrap administrator in with the local link, as `lakana server start --local`
 * does, and waits for Home. The passkey offer comes only while they have none; it is declined,
 * as adding one would end the setup link a test of another file needs.
 *
 * @param page - A page of a fresh context.
 * @param request - The request context.
 */
export async function signInLocally(page: Page, request: APIRequestContext): Promise<void> {
  await page.goto(await localLink(request));
  const landed = page.getByRole("heading", { level: 1, name: /^(Add a passkey|Home)$/ });
  await expect(landed).toBeVisible();
  if ((await landed.textContent()) === "Add a passkey") {
    await page.getByRole("button", { name: "Not now" }).click();
  }
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();
}

/**
 * A name no earlier test of this run used.
 *
 * @param prefix - The start of the name.
 * @returns The name.
 */
export function uniqueName(prefix: string): string {
  return `${prefix}-${Math.random().toString(36).slice(2, 8)}`;
}

/**
 * Adds a virtual authenticator (Chromium only) that holds resident keys and verifies users.
 *
 * @param context - The browser context.
 * @param page - A page of the context.
 * @returns The CDP session.
 */
export async function addAuthenticator(context: BrowserContext, page: Page): Promise<CDPSession> {
  const cdp = await context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "internal",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
  return cdp;
}

/**
 * Posts JSON as the bootstrap administrator and throws unless it succeeded.
 *
 * @param request - The request context.
 * @param path - The API path.
 * @param body - The JSON body.
 */
async function create(request: APIRequestContext, path: string, body: object): Promise<void> {
  const response = await request.post(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
    data: body,
  });
  await ensureOk(`POST ${path}`, response);
}

/**
 * The directory of an environment's files: its `file://` root as {@link createEnvironment}
 * gives it, under `ui/.e2e-server/`, which the server's start clears.
 *
 * @param name - The environment's name.
 * @returns The directory's absolute path.
 */
export function lakeRoot(name: string): string {
  return resolve(import.meta.dirname, "..", ".e2e-server", `lake-${name}`);
}

/**
 * Creates an environment whose files live under `ui/.e2e-server/`, which the server's start
 * clears.
 *
 * @param request - The request context.
 * @param name - The environment's name; unique in the run.
 * @param options - `protected` for a protected environment; unprotected by default.
 * @param options.protected - Whether the environment is protected.
 * @returns Resolves once the server answered.
 */
export function createEnvironment(
  request: APIRequestContext,
  name: string,
  options: { readonly protected?: boolean } = {},
): Promise<void> {
  return create(request, "/api/v1/environments", {
    name,
    is_protected: options.protected === true,
    storage: {
      scheme: "file",
      root: `file://${lakeRoot(name)}`,
      options: {},
    },
  });
}

/**
 * Writes a file into an environment's storage, as a person drops a file under `raw/` for an
 * external table to read. The directories are made as needed.
 *
 * @param environment - The environment, created by {@link createEnvironment}.
 * @param relative - The file's path under the environment's root, such as `raw/orders/a.csv`.
 * @param content - The file's text.
 */
export function writeRawFile(environment: string, relative: string, content: string): void {
  const file = resolve(lakeRoot(environment), relative);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, content);
}

/**
 * The path of an artifact's routes.
 *
 * @param environment - The environment.
 * @param artifact - The artifact's dotted name, such as `ml.model`; its namespace must exist.
 * @returns The path, without a trailing `/`.
 */
function artifactPath(environment: string, artifact: string): string {
  const dot = artifact.lastIndexOf(".");
  return `/api/v1/environments/${environment}/namespaces/${artifact.slice(0, dot)}/artifacts/${artifact.slice(dot + 1)}`;
}

/**
 * The manifest of an upload, as `lakana artifact upload` sends it
 * (`packages/lakana/src/lakana/_artifact_manifest.py`): a directory of files, sorted by path.
 *
 * @param files - Each file's text by its path.
 * @returns The manifest.
 */
function manifest(files: Readonly<Record<string, string>>): object {
  return {
    format: 1,
    is_directory: true,
    files: Object.keys(files)
      .sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)))
      .map((path) => {
        const bytes = Buffer.from(files[path] ?? "");
        return {
          path,
          size: bytes.length,
          sha256: createHash("sha256").update(bytes).digest("hex"),
        };
      }),
  };
}

/**
 * Stores a version of an artifact as the bootstrap administrator, the way the SDK does: begin an
 * upload with the manifest, put each file the server is missing, and commit. The first upload
 * creates the artifact.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param artifact - The artifact's dotted name, such as `ml.model`; its namespace must exist.
 * @param files - Each file's text by its path in the version.
 * @returns The version's number.
 */
export async function uploadArtifact(
  request: APIRequestContext,
  environment: string,
  artifact: string,
  files: Readonly<Record<string, string>>,
): Promise<number> {
  const headers = { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` };
  const base = artifactPath(environment, artifact);
  const begun = await request.post(`${base}/uploads`, { headers, data: manifest(files) });
  await ensureOk(`POST ${base}/uploads`, begun);
  const { upload_id: id, missing } = (await begun.json()) as {
    upload_id: string;
    missing: string[];
  };
  for (const text of Object.values(files)) {
    const bytes = Buffer.from(text);
    const sha256 = createHash("sha256").update(bytes).digest("hex");
    if (missing.includes(sha256)) {
      const path = `${base}/uploads/${id}/blobs/${sha256}`;
      await ensureOk(
        `PUT ${path}`,
        await request.put(path, {
          headers: { ...headers, "Content-Type": "application/octet-stream" },
          data: bytes,
        }),
      );
      missing.splice(missing.indexOf(sha256), 1);
    }
  }
  const committed = await request.post(`${base}/uploads/${id}/commit`, {
    headers,
    data: { sources: [] },
  });
  await ensureOk(`POST ${base}/uploads/${id}/commit`, committed);
  return ((await committed.json()) as { version: number }).version;
}

/**
 * The headers a request needs to act as the page's signed-in person: the page's CSRF token, and
 * the origin. The session cookie comes with the page's own request context.
 *
 * @param page - The page, signed in.
 * @returns The headers.
 */
async function sessionHeaders(page: Page): Promise<Record<string, string>> {
  const token = await page.evaluate((key) => localStorage.getItem(key), CSRF_STORAGE_KEY);
  return { "X-Lakana-CSRF": token ?? "", Origin: ORIGIN };
}

/**
 * Reads the language stored for the signed-in page's person, as the command line would read it
 * from `GET /api/v1/whoami`; the server leaves it out while none is stored.
 *
 * @param page - The page, signed in.
 * @returns The language tag, or null for Automatic.
 */
export async function storedLanguageOf(page: Page): Promise<string | null> {
  const response = await page.request.get("/api/v1/whoami", {
    headers: await sessionHeaders(page),
  });
  await ensureOk("GET /api/v1/whoami", response);
  return ((await response.json()) as { language?: string | null }).language ?? null;
}

/**
 * Begins an upload of one small file as the signed-in page's person, with the page's session and
 * CSRF token, so that the upload is the person's own, and leaves it open.
 *
 * @param page - The page, signed in.
 * @param environment - The environment.
 * @param artifact - The artifact's dotted name, such as `ml.model`.
 * @returns The upload's id.
 */
export async function beginUploadAs(
  page: Page,
  environment: string,
  artifact: string,
): Promise<string> {
  const path = `${artifactPath(environment, artifact)}/uploads`;
  const response = await page.request.post(path, {
    headers: await sessionHeaders(page),
    data: manifest({ "notes.txt": "not finished" }),
  });
  await ensureOk(`POST ${path}`, response);
  return ((await response.json()) as { upload_id: string }).upload_id;
}

/**
 * Reads an artifact as the bootstrap administrator, to see whether it is still there and what
 * its versions are.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param artifact - The artifact's dotted name.
 * @returns The HTTP status of the artifact's read, and its versions (none once it is gone).
 */
export async function artifactState(
  request: APIRequestContext,
  environment: string,
  artifact: string,
): Promise<{ status: number; versions: { version: number; deleted_at: string | null }[] }> {
  const headers = { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` };
  const base = artifactPath(environment, artifact);
  const status = (await request.get(base, { headers })).status();
  if (status !== 200) {
    return { status, versions: [] };
  }
  const response = await request.get(`${base}/versions`, { headers });
  await ensureOk(`GET ${base}/versions`, response);
  const { items } = (await response.json()) as {
    items: { version: number; deleted_at: string | null }[];
  };
  return { status, versions: items };
}

/**
 * Lists the signed-in page's person's own open uploads of an artifact, with the page's session
 * and CSRF token.
 *
 * @param page - The page, signed in.
 * @param environment - The environment.
 * @param artifact - The artifact's dotted name.
 * @returns The uploads' ids.
 */
export async function uploadsAs(
  page: Page,
  environment: string,
  artifact: string,
): Promise<string[]> {
  const path = `/api/v1/environments/${environment}/artifacts/uploads?name=${encodeURIComponent(artifact)}`;
  const response = await page.request.get(path, { headers: await sessionHeaders(page) });
  await ensureOk(`GET ${path}`, response);
  return ((await response.json()) as { items: { upload_id: string }[] }).items.map(
    (item) => item.upload_id,
  );
}

/**
 * Creates a namespace; its parent must exist.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param path - The dotted path, such as `gold.sales`.
 * @returns Resolves once the server answered.
 */
export function createNamespace(
  request: APIRequestContext,
  environment: string,
  path: string,
): Promise<void> {
  return create(request, `/api/v1/environments/${environment}/namespaces`, { path });
}

/**
 * Creates a managed table.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param namespace - The dotted namespace.
 * @param name - The table's name.
 * @param columns - The columns' names; each is a nullable string.
 * @returns Resolves once the server answered.
 */
export function createTable(
  request: APIRequestContext,
  environment: string,
  namespace: string,
  name: string,
  columns: readonly string[],
): Promise<void> {
  return create(request, `/api/v1/environments/${environment}/namespaces/${namespace}/tables`, {
    name,
    schema: columns.map((column) => ({ name: column, type: "string", nullable: true })),
  });
}

/**
 * Drops a table, as the platform's own token does.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param namespace - The dotted namespace.
 * @param name - The table's name.
 * @returns Resolves once the server answered.
 */
export async function dropTable(
  request: APIRequestContext,
  environment: string,
  namespace: string,
  name: string,
): Promise<void> {
  const path = `/api/v1/environments/${environment}/namespaces/${namespace}/tables/${name}`;
  const response = await request.delete(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  await ensureOk(`DELETE ${path}`, response);
}

/**
 * Lets a person read one table.
 *
 * @param request - The request context.
 * @param principal - The person.
 * @param environment - The environment.
 * @param namespace - The dotted namespace.
 * @param table - The table's name.
 * @returns Resolves once the server answered.
 */
export function grantTableRead(
  request: APIRequestContext,
  principal: string,
  environment: string,
  namespace: string,
  table: string,
): Promise<void> {
  return create(request, "/api/v1/grants", {
    principal,
    action: "READ_TABLE",
    kind: "TABLE",
    environment,
    namespace,
    table,
  });
}

/**
 * Gives a person one right on an environment, or on a namespace of it.
 *
 * @param request - The request context.
 * @param principal - The person.
 * @param action - The right, such as `READ_NAMESPACE`.
 * @param environment - The environment.
 * @param namespace - The dotted namespace the right is bound to; the whole environment without.
 * @returns Resolves once the server answered.
 */
export function grantOn(
  request: APIRequestContext,
  principal: string,
  action: string,
  environment: string,
  namespace?: string,
): Promise<void> {
  return create(request, "/api/v1/grants", {
    principal,
    action,
    environment,
    ...(namespace === undefined ? { kind: "ENVIRONMENT" } : { kind: "NAMESPACE", namespace }),
  });
}

/**
 * Signs a newly invited person in with a passkey and waits for Home (Chromium only). `prepare`
 * runs once the person exists and before Home reads what they may do, so it is the place to
 * grant them something.
 *
 * @param browser - The browser.
 * @param request - The request context.
 * @param prepare - Called with the person's name before the passkey step.
 * @returns The page, on Home, and the person's name.
 */
export async function invitedPerson(
  browser: Browser,
  request: APIRequestContext,
  prepare: (name: string) => Promise<void>,
): Promise<{ page: Page; name: string }> {
  const name = uniqueName("ada");
  const page = await freshPage(browser);
  await addAuthenticator(page.context(), page);
  await page.goto(await inviteLink(request, name));
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Add a passkey" })).toBeVisible();
  // The person exists once the invite is redeemed.
  await prepare(name);
  await page.getByRole("button", { name: "Add a passkey" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();
  return { page, name };
}

/**
 * Waits for the welcome of a person with access who has never seen the tour, skips it, and waits
 * until the server has recorded that, so that a page loaded next does not show it again.
 *
 * @param page - The page, on Home.
 */
export async function skipTheWelcome(page: Page): Promise<void> {
  const welcome = page.getByRole("dialog", { name: "Welcome to Lakana" });
  await expect(welcome).toBeVisible();
  // The tour is remembered by the server; a page loaded before the answer would show it again.
  const remembered = page.waitForResponse(
    (response) =>
      response.request().method() === "PATCH" && response.url().endsWith("/interface-state"),
  );
  await welcome.getByRole("button", { name: "Skip" }).click();
  await remembered;
  await expect(welcome).toBeHidden();
}

/**
 * Reads the state of a query run, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param queryId - The query's id.
 * @returns The state, such as `QUEUED` or `CANCELLED`.
 */
export async function queryStatus(
  request: APIRequestContext,
  environment: string,
  queryId: string,
): Promise<string> {
  const path = `/api/v1/environments/${environment}/queries/${queryId}`;
  const response = await request.get(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  await ensureOk(`GET ${path}`, response);
  return ((await response.json()) as { status: string }).status;
}

/**
 * Cancels every queued or running run of an environment, as the bootstrap administrator, so that a
 * test that started runs leaves none for the worker of a later test to pick up.
 *
 * @param request - The request context.
 * @param environment - The environment.
 */
export async function cancelRuns(request: APIRequestContext, environment: string): Promise<void> {
  const base = `/api/v1/environments/${environment}/runs`;
  const headers = { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` };
  const listed = await request.get(base, { headers });
  await ensureOk(`GET ${base}`, listed);
  const { items } = (await listed.json()) as { items: { id: string; status: string }[] };
  for (const run of items.filter((each) => each.status === "queued" || each.status === "running")) {
    const path = `${base}/${run.id}/cancel`;
    await ensureOk(`POST ${path}`, await request.post(path, { headers }));
  }
}

/**
 * Signs the bootstrap administrator in on Home without the welcome.
 *
 * @param browser - The browser.
 * @param request - The request context.
 * @returns The page.
 */
export async function administrator(browser: Browser, request: APIRequestContext): Promise<Page> {
  await skipTheTour(request);
  const page = await freshPage(browser);
  await signInLocally(page, request);
  return page;
}

/**
 * Reads a table's status as the bootstrap administrator, to see whether it is still there.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param namespace - The dotted namespace.
 * @param name - The table's name.
 * @returns The HTTP status: 200 when the table exists, 404 when it does not.
 */
export async function tableStatus(
  request: APIRequestContext,
  environment: string,
  namespace: string,
  name: string,
): Promise<number> {
  const path = `/api/v1/environments/${environment}/namespaces/${namespace}/tables/${name}`;
  const response = await request.get(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  return response.status();
}

/**
 * Reads a namespace's status as the bootstrap administrator, to see whether it is still there.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param path - The dotted namespace.
 * @returns The HTTP status: 200 when the namespace exists, 404 when it does not.
 */
export async function namespaceStatus(
  request: APIRequestContext,
  environment: string,
  path: string,
): Promise<number> {
  const response = await request.get(`/api/v1/environments/${environment}/namespaces/${path}`, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  return response.status();
}

/**
 * Registers a repository through the API and records a project version of it that produced
 * tables, with no deployment after it, so those tables are orphans. A deploy needs a git host
 * and a worker, which this suite has neither of; the version row is one of three things written
 * straight into the server's SQLite file (`ui/.e2e-server/lakana.db`), and the API reads it
 * back as it would a deployed one.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param repository - The repository's name; unique in the run.
 * @param tables - The dotted names of the tables the project version produced.
 * @returns Resolves once the version is recorded.
 */
export async function recordOrphanedVersion(
  request: APIRequestContext,
  environment: string,
  repository: string,
  tables: readonly string[],
): Promise<void> {
  await create(request, "/api/v1/repositories", {
    name: repository,
    kind: "https",
    url: `https://github.com/acme/${repository}.git`,
  });
  const database = new DatabaseSync(resolve(import.meta.dirname, "..", ".e2e-server", "lakana.db"));
  try {
    const ids = (sql: string, name: string): string =>
      (database.prepare(sql).get(name) as { id: string }).id;
    database
      .prepare(
        `INSERT INTO job_versions (id, repository_id, environment_id, commit_sha, manifest_json,
           code_uri, code_sha256, created_at)
         VALUES (?, ?, ?, ?, ?, 's3://bucket/code.tar.gz', ?, '2026-11-01 08:00:00.000000')`,
      )
      .run(
        randomUUID().replaceAll("-", ""),
        ids("SELECT id FROM repositories WHERE name = ?", repository),
        ids("SELECT id FROM environments WHERE name = ?", environment),
        "a".repeat(40),
        JSON.stringify({
          version: 1,
          assets: tables.map((table) => ({ table, references: [] })),
          edges: [],
          external_inputs: [],
        }),
        "0".repeat(64),
      );
  } finally {
    database.close();
  }
}

/** A job of a deployed project, as {@link recordDeployedJob} records it. */
export interface DeployedJob {
  /** The job's name. */
  readonly name: string;
  /** The dotted table the project builds and the job runs. */
  readonly table: string;
  /** The job's cron expression, in `Europe/Berlin`. */
  readonly cron: string;
  /** The name of the secret that holds the job's Slack webhook. */
  readonly secret: string;
}

/**
 * The form SQLAlchemy writes a UTC time in on SQLite: no zone, six digits of a second.
 *
 * @param at - The time.
 * @returns The text.
 */
function sqliteTime(at: Date): string {
  return `${at.toISOString().slice(0, 23).replace("T", " ")}000`;
}

/** One project version of a repository, as {@link recordDeployHistory} records it. */
export interface DeployedVersion {
  /** The full commit the version was deployed from. */
  readonly commit: string;
  /** The jobs the version declares, each with the table it builds and runs. */
  readonly jobs: readonly DeployedJob[];
  /** The whole manifest, in place of the one the jobs make; for assets with lineage. */
  readonly manifest?: object;
}

/**
 * Registers a repository through the API and records it as deployed in an environment with one
 * job: a project version whose manifest builds one table and declares the job (selecting that
 * table, on a schedule, notifying Slack through a secret), its succeeded deploy, the
 * environment's pointer to that version, and the job's schedule row, as a deploy would leave
 * them. It is {@link recordDeployHistory} of one version.
 *
 * @param request - The request context.
 * @param environment - The environment; unprotected.
 * @param repository - The repository's name; unique in the run.
 * @param job - The job.
 * @returns Resolves once the deploy is recorded.
 */
export async function recordDeployedJob(
  request: APIRequestContext,
  environment: string,
  repository: string,
  job: DeployedJob,
): Promise<void> {
  await recordDeployHistory(request, environment, repository, [
    { commit: "b".repeat(40), jobs: [job] },
  ]);
}

/**
 * Registers a repository through the API and records its deploys to an environment, oldest
 * first: for each version a project version whose manifest builds its jobs' tables and declares
 * its jobs (each selecting its table, on a schedule, notifying Slack through a secret) and a
 * succeeded deploy of its commit that made it, an hour apart; the last version is current, with
 * the environment's pointer to it and its jobs' schedule rows. A deploy needs a git host and a
 * worker, which this suite has neither of; like {@link recordOrphanedVersion}, the rows are
 * written straight into the server's SQLite file (`ui/.e2e-server/lakana.db`), the columns those
 * of `JobVersion`, `DeployRun`, `EnvironmentDeployment` (`models/deploy.py`) and `JobSchedule`
 * (`models/job.py`), and the API reads them back as it would real deploys'. The deploys name no
 * person (as one whose account was deleted), and no run principal is bound, so a start by hand in
 * an unprotected environment runs as the person who starts it.
 *
 * @param request - The request context.
 * @param environment - The environment; unprotected.
 * @param repository - The repository's name; unique in the run.
 * @param versions - The versions, oldest first; at least one.
 * @returns Resolves once the deploys are recorded.
 */
export async function recordDeployHistory(
  request: APIRequestContext,
  environment: string,
  repository: string,
  versions: readonly DeployedVersion[],
): Promise<void> {
  await create(request, "/api/v1/repositories", {
    name: repository,
    kind: "https",
    url: `https://github.com/acme/${repository}.git`,
  });
  const database = new DatabaseSync(resolve(import.meta.dirname, "..", ".e2e-server", "lakana.db"));
  try {
    const ids = (sql: string, name: string): string =>
      (database.prepare(sql).get(name) as { id: string }).id;
    const repositoryId = ids("SELECT id FROM repositories WHERE name = ?", repository);
    const environmentId = ids("SELECT id FROM environments WHERE name = ?", environment);
    const now = Date.now();
    let versionId = "";
    versions.forEach((version, index) => {
      versionId = randomUUID().replaceAll("-", "");
      const at = sqliteTime(new Date(now - (versions.length - index) * 3_600_000));
      const manifest = version.manifest ?? {
        version: 1,
        assets: version.jobs.map((job) => ({ table: job.table, references: [] })),
        edges: [],
        external_inputs: [],
        jobs: Object.fromEntries(
          version.jobs.map((job) => [
            job.name,
            {
              select: [job.table],
              schedule: { cron: job.cron, timezone: "Europe/Berlin" },
              notify: { webhook: job.secret, format: "slack" },
            },
          ]),
        ),
      };
      database
        .prepare(
          `INSERT INTO job_versions (id, repository_id, environment_id, commit_sha, manifest_json,
             code_uri, code_sha256, created_at)
           VALUES (?, ?, ?, ?, ?, 's3://bucket/code.tar.gz', ?, ?)`,
        )
        .run(
          versionId,
          repositoryId,
          environmentId,
          version.commit,
          JSON.stringify(manifest),
          "0".repeat(64),
          at,
        );
      // The enums are stored by their names (`DeployKind`, `DeployStatus`).
      database
        .prepare(
          `INSERT INTO deploy_runs (id, environment_id, repository_id, principal_id, kind,
             requested_ref, resolved_sha, status, job_version_id, created_at, started_at,
             finished_at)
           VALUES (?, ?, ?, NULL, 'DEPLOY', 'main', ?, 'SUCCEEDED', ?, ?, ?, ?)`,
        )
        .run(
          randomUUID().replaceAll("-", ""),
          environmentId,
          repositoryId,
          version.commit,
          versionId,
          at,
          at,
          at,
        );
    });
    database
      .prepare(
        `INSERT INTO environment_deployments (environment_id, repository_id,
           current_job_version_id, run_as_principal_id, updated_at)
         VALUES (?, ?, ?, NULL, ?)`,
      )
      .run(environmentId, repositoryId, versionId, sqliteTime(new Date(now)));
    // The scheduler would work the next time out; any time ahead does for a server with no worker.
    for (const job of versions.at(-1)?.jobs ?? []) {
      database
        .prepare(
          `INSERT INTO job_schedules (id, environment_id, repository_id, job, next_fire_at, paused)
           VALUES (?, ?, ?, ?, ?, 0)`,
        )
        .run(
          randomUUID().replaceAll("-", ""),
          environmentId,
          repositoryId,
          job.name,
          sqliteTime(new Date(now + 86_400_000)),
        );
    }
  } finally {
    database.close();
  }
}

/**
 * Opens the server's SQLite file (`ui/.e2e-server/lakana.db`) for the record helpers below.
 *
 * @returns The database; close it when done.
 */
function serverDatabase(): DatabaseSync {
  return new DatabaseSync(resolve(import.meta.dirname, "..", ".e2e-server", "lakana.db"));
}

/**
 * The id of a table, as the server stores it.
 *
 * @param database - The server's database.
 * @param environment - The environment.
 * @param dotted - The table's dotted name, such as `gold.sales.fact_sales`.
 * @returns The id: 32 hex digits.
 */
function tableId(database: DatabaseSync, environment: string, dotted: string): string {
  const dot = dotted.lastIndexOf(".");
  const row = database
    .prepare(
      `SELECT tables.id AS id FROM tables
         JOIN namespaces ON namespaces.id = tables.namespace_id
         JOIN environments ON environments.id = namespaces.environment_id
       WHERE environments.name = ? AND namespaces.path = ? AND tables.name = ?`,
    )
    // The server joins a namespace's levels with the unit separator.
    .get(environment, dotted.slice(0, dot).replaceAll(".", "\u001f"), dotted.slice(dot + 1)) as {
    id: string;
  };
  return row.id;
}

/** A run of a deployed project, as {@link recordRun} records it. */
export interface RecordedRun {
  /** The run's id as 32 hex digits, so a test can search by its first characters. */
  readonly id: string;
  /** The job the run belongs to. */
  readonly job: string;
  /** How long ago the run started, in minutes. */
  readonly startedMinutesAgo: number;
}

/**
 * Records a succeeded run of a repository that {@link recordDeployedJob} deployed, as a worker
 * would have left it: only a worker finishes a run, and this suite has none for it, so the row
 * is written straight into the server's SQLite file, the columns those of `Run`
 * (`models/run.py`); the run page and the search read it back as they would a real one's. The
 * enums are stored by their names (`RunKind`, `RunStatus`, `RunTrigger`).
 *
 * @param environment - The environment.
 * @param repository - The deployed repository.
 * @param run - The run.
 */
export function recordRun(environment: string, repository: string, run: RecordedRun): void {
  const database = serverDatabase();
  try {
    const row = database
      .prepare(
        `SELECT job_versions.id AS version, environments.id AS environment,
                repositories.id AS repository
           FROM environment_deployments
           JOIN job_versions ON job_versions.id = environment_deployments.current_job_version_id
           JOIN environments ON environments.id = environment_deployments.environment_id
           JOIN repositories ON repositories.id = environment_deployments.repository_id
          WHERE environments.name = ? AND repositories.name = ?`,
      )
      .get(environment, repository) as { version: string; environment: string; repository: string };
    const started = Date.now() - run.startedMinutesAgo * 60_000;
    database
      .prepare(
        `INSERT INTO runs (id, environment_id, repository_id, job_version_id, kind,
           selection_json, status, cancel_requested, created_at, started_at, finished_at, job,
           trigger, missed)
         VALUES (?, ?, ?, ?, 'FULL', '{}', 'SUCCEEDED', 0, ?, ?, ?, ?, 'MANUAL', 0)`,
      )
      .run(
        run.id,
        row.environment,
        row.repository,
        row.version,
        sqliteTime(new Date(started)),
        sqliteTime(new Date(started)),
        sqliteTime(new Date(started + 60_000)),
        run.job,
      );
  } finally {
    database.close();
  }
}

/**
 * Records a reference a table declares to another, as a deploy of its asset header
 * (`references: {column: table}`) would. Only a deploy writes one, and this suite has no git
 * host, so the row is written straight into the server's SQLite file, the columns those of
 * `DeclaredReference` (`models/declared_reference.py`); the References tab, the graph and its
 * join paths read it back as they would a deployed one.
 *
 * @param environment - The environment.
 * @param table - The dotted table that declares it.
 * @param column - Its column that references the target.
 * @param target - The dotted table it points at.
 * @param targetColumn - The target's column it must match.
 */
export function recordReference(
  environment: string,
  table: string,
  column: string,
  target: string,
  targetColumn: string,
): void {
  const database = serverDatabase();
  try {
    const environmentId = (
      database.prepare("SELECT id FROM environments WHERE name = ?").get(environment) as {
        id: string;
      }
    ).id;
    database
      .prepare(
        `INSERT INTO table_references (id, environment_id, source_table_id, source_column,
           target_name, target_column, at_column)
         VALUES (?, ?, ?, ?, ?, ?, NULL)`,
      )
      .run(
        randomUUID().replaceAll("-", ""),
        environmentId,
        tableId(database, environment, table),
        column,
        target,
        targetColumn,
      );
  } finally {
    database.close();
  }
}

/** A glossary term, as {@link recordGlossaryTerm} records it. */
export interface RecordedTerm {
  /** The term's id in the glossary. */
  readonly key: string;
  /** The name, in the main language. */
  readonly name: string;
  /** The definition, in the main language. */
  readonly definition: string;
  /** The main-language synonyms. */
  readonly synonyms?: readonly string[];
  /** The tables and columns it points to, each a dotted table and its column or none. */
  readonly links: readonly { readonly table: string; readonly column?: string }[];
}

/**
 * Records a glossary term of a repository, as a deploy of its `glossary/` files would. Only a
 * deploy writes one, and this suite has no git host, so the rows are written straight into the
 * server's SQLite file, the columns those of `GlossaryTerm`, `GlossaryTermText` and
 * `GlossaryTermLink` (`models/glossary_term.py`); the Glossary and a term's page read it back as
 * they would a deployed one.
 *
 * @param environment - The environment.
 * @param repository - The name of a repository already registered, which owns the term.
 * @param term - The term.
 */
export function recordGlossaryTerm(
  environment: string,
  repository: string,
  term: RecordedTerm,
): void {
  const database = serverDatabase();
  try {
    const id = (sql: string, name: string): string =>
      (database.prepare(sql).get(name) as { id: string }).id;
    const termId = randomUUID().replaceAll("-", "");
    database
      .prepare(
        `INSERT INTO glossary_terms (id, environment_id, repository_id, term_key, name, definition,
           owner, main_language, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, 'finance', NULL, '2026-11-01 08:00:00.000000',
           '2026-11-01 08:00:00.000000')`,
      )
      .run(
        termId,
        id("SELECT id FROM environments WHERE name = ?", environment),
        id("SELECT id FROM repositories WHERE name = ?", repository),
        term.key,
        term.name,
        term.definition,
      );
    (term.synonyms ?? []).forEach((word, position) => {
      database
        .prepare(
          `INSERT INTO glossary_term_texts (term_id, language, field, position, text)
           VALUES (?, '', 'synonym', ?, ?)`,
        )
        .run(termId, position, word);
    });
    term.links.forEach((link, position) => {
      database
        .prepare(
          `INSERT INTO glossary_term_links (term_id, position, table_name, column_name)
           VALUES (?, ?, ?, ?)`,
        )
        .run(termId, position, link.table, link.column ?? null);
    });
  } finally {
    database.close();
  }
}

/**
 * Records a text of a table in another language, as a deploy of its translation file would:
 * a `TextTranslation` row with the project's text, and the table's `text_languages` that lists
 * it (`models/text_translation.py`, `models/table.py`).
 *
 * @param environment - The environment.
 * @param table - The dotted table.
 * @param language - The language tag, such as `de`.
 * @param field - ``label`` or ``description``.
 * @param text - The text.
 */
export function recordTableTranslation(
  environment: string,
  table: string,
  language: string,
  field: "label" | "description",
  text: string,
): void {
  const database = serverDatabase();
  try {
    const id = tableId(database, environment, table);
    database
      .prepare(
        `INSERT INTO text_translations (id, table_id, subject, name, language, field, text_project,
           text_edited)
         VALUES (?, ?, 'table', '', ?, ?, ?, NULL)`,
      )
      .run(randomUUID().replaceAll("-", ""), id, language, field, text);
    database
      .prepare("UPDATE tables SET text_languages = ? WHERE id = ?")
      .run(JSON.stringify([language]), id);
  } finally {
    database.close();
  }
}

/**
 * Sets a table's description in the main language through the API, as an edit in the table's
 * page does, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param namespace - The dotted namespace.
 * @param name - The table's name.
 * @param description - The text.
 * @returns Resolves once the server answered.
 */
export async function describeTableAs(
  request: APIRequestContext,
  environment: string,
  namespace: string,
  name: string,
  description: string,
): Promise<void> {
  const path = `/api/v1/environments/${environment}/namespaces/${namespace}/tables/${name}?lang=en`;
  const response = await request.patch(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
    data: { description },
  });
  await ensureOk(`PATCH ${path}`, response);
}

/**
 * Records the results of one check of a table, one run each, oldest first, an hour apart, as a
 * worker would leave them: a run of a recorded project version ({@link recordOrphanedVersion}),
 * its task that wrote the table, and the check's result. A run needs a deployed project and a
 * worker, which this suite has neither of; the rows are written straight into the server's SQLite
 * file, the columns those of `Run`, `TaskRun` (`models/run.py`) and `CheckResult`
 * (`models/check_result.py`), whose enums are stored by their names.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param repository - The repository's name for the project version; unique in the run.
 * @param table - The dotted table checked.
 * @param check - The check's short name, such as `amount_positive`.
 * @param outcomes - Each run's outcome, oldest first, such as `PASSED` or `FAILED`.
 * @returns Resolves once the results are recorded.
 */
export async function recordCheckResults(
  request: APIRequestContext,
  environment: string,
  repository: string,
  table: string,
  check: string,
  outcomes: readonly ("PASSED" | "FAILED")[],
): Promise<void> {
  await recordOrphanedVersion(request, environment, repository, [table]);
  const database = serverDatabase();
  try {
    const id = (sql: string, name: string): string =>
      (database.prepare(sql).get(name) as { id: string }).id;
    const environmentId = id("SELECT id FROM environments WHERE name = ?", environment);
    const repositoryId = id("SELECT id FROM repositories WHERE name = ?", repository);
    const versionId = id("SELECT id FROM job_versions WHERE repository_id = ?", repositoryId);
    const checked = tableId(database, environment, table);
    const now = Date.now();
    outcomes.forEach((outcome, index) => {
      const at = sqliteTime(new Date(now - (outcomes.length - index) * 3_600_000));
      const run = randomUUID().replaceAll("-", "");
      const task = randomUUID().replaceAll("-", "");
      database
        .prepare(
          `INSERT INTO runs (id, environment_id, repository_id, job_version_id, kind,
             selection_json, status, cancel_requested, created_at, started_at, finished_at)
           VALUES (?, ?, ?, ?, 'FULL', '{}', 'SUCCEEDED', 0, ?, ?, ?)`,
        )
        .run(run, environmentId, repositoryId, versionId, at, at, at);
      database
        .prepare(
          `INSERT INTO task_runs (id, run_id, asset, status, attempt, max_attempts,
             timeout_seconds, retry_delay_seconds, upstream_json, conflict_retried, has_checks,
             started_at, finished_at)
           VALUES (?, ?, ?, 'SUCCEEDED', 1, 1, 3600, 60, '[]', 0, 1, ?, ?)`,
        )
        .run(task, run, table, at, at);
      database
        .prepare(
          `INSERT INTO check_results (id, run_id, task_run_id, environment_id, check_name,
             check_path, table_name, table_id, on_failure, outcome, failing_rows, started_at,
             finished_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'warn', ?, ?, ?, ?)`,
        )
        .run(
          randomUUID().replaceAll("-", ""),
          run,
          task,
          environmentId,
          `${table}/${check}`,
          `checks/${check}.sql`,
          table,
          checked,
          outcome,
          outcome === "FAILED" ? 3 : 0,
          at,
          at,
        );
    });
  } finally {
    database.close();
  }
}

/**
 * Creates a connection through the API as the bootstrap administrator, which needs no passkey
 * touch.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param body - The connection: `name`, `kind`, `address`, `settings`, and its secret.
 * @returns Resolves once the server answered.
 */
export function createConnection(
  request: APIRequestContext,
  environment: string,
  body: object,
): Promise<void> {
  return create(request, `/api/v1/environments/${environment}/connections`, body);
}

/**
 * Reads a connection's status as the bootstrap administrator, to see whether it is still there.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param name - The connection.
 * @returns The HTTP status: 200 when the connection exists, 404 when it does not.
 */
export async function connectionStatus(
  request: APIRequestContext,
  environment: string,
  name: string,
): Promise<number> {
  const response = await request.get(`/api/v1/environments/${environment}/connections/${name}`, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  return response.status();
}

/**
 * Moves a person's last passkey touch an hour into the past on every open session, so the next
 * action that needs a recent touch meets `StepUpRequired`, as after 15 minutes of work without
 * one. The server has no way to age a touch, so this, like {@link recordOrphanedVersion}, writes
 * straight into its SQLite file; the server reads the session from it on every request.
 *
 * @param name - The person's name.
 */
export function ageThePasskeyTouch(name: string): void {
  const anHourAgo = sqliteTime(new Date(Date.now() - 3_600_000));
  const database = new DatabaseSync(resolve(import.meta.dirname, "..", ".e2e-server", "lakana.db"));
  try {
    const changed = database
      .prepare(
        `UPDATE browser_sessions SET last_touch_at = ?
         WHERE ended_at IS NULL
           AND principal_id = (SELECT id FROM principals WHERE name = ?)`,
      )
      .run(anHourAgo, name);
    if (Number(changed.changes) === 0) {
      throw new Error(`no open session of ${name} to age`);
    }
  } finally {
    database.close();
  }
}

/** What the page says for the server's 409 `no_passkey`: the account has no passkey to touch. */
export const NO_PASSKEY =
  "Your account has no passkey yet, and this action needs a passkey touch. Add one first under Passkeys and sessions, in the menu under your name, then try again.";

/**
 * The saved queries a signed-in page's person sees in an environment, read with the page's
 * session and CSRF token.
 *
 * @param page - The page, signed in.
 * @param environment - The environment.
 * @returns The answer's status, and the names it lists (none for a refusal).
 */
export async function savedQueriesAs(
  page: Page,
  environment: string,
): Promise<{ status: number; names: string[] }> {
  const response = await page.request.get(`/api/v1/saved-queries?environment=${environment}`, {
    headers: await sessionHeaders(page),
  });
  if (!response.ok()) {
    return { status: response.status(), names: [] };
  }
  const { items } = (await response.json()) as { items: { name: string }[] };
  return { status: response.status(), names: items.map((item) => item.name) };
}

/**
 * Submits a query as the signed-in page's person, with the page's session and CSRF token, so that
 * the run (and its `QUERY_COMPLETED` event) is the person's own.
 *
 * @param page - The page, signed in.
 * @param environment - The environment.
 * @param sql - The SQL text.
 * @returns The run's id.
 */
export async function submitQueryAs(page: Page, environment: string, sql: string): Promise<string> {
  const path = `/api/v1/environments/${environment}/queries`;
  const response = await page.request.post(path, {
    headers: await sessionHeaders(page),
    data: { sql },
  });
  await ensureOk(`POST ${path}`, response);
  return ((await response.json()) as { query_id: string }).query_id;
}

/**
 * Reads the state of a run as the signed-in page's person, who submitted it: another person's run,
 * the bootstrap administrator's included, answers 404.
 *
 * @param page - The page, signed in.
 * @param environment - The environment.
 * @param queryId - The run's id.
 * @returns The state, such as `QUEUED` or `SUCCEEDED`.
 */
export async function queryStatusAs(
  page: Page,
  environment: string,
  queryId: string,
): Promise<string> {
  const path = `/api/v1/environments/${environment}/queries/${queryId}`;
  const response = await page.request.get(path, { headers: await sessionHeaders(page) });
  await ensureOk(`GET ${path}`, response);
  return ((await response.json()) as { status: string }).status;
}

/**
 * How long `startWorker` waits for the worker it started to count as alive. A worker usually counts
 * within seconds (about one locally); this is a ceiling, reached only when it never does.
 */
const WORKER_START_MS = 90_000;

/** How long the stop `startWorker` returns waits for the worker to drain before it kills it. */
const WORKER_STOP_MS = 30_000;

/**
 * Gives the running test or hook the time of a wait that a helper adds.
 *
 * In a test, the wait is added to the test's timeout, whatever it was set to. In a hook it is
 * added to the project's timeout, which a `beforeAll` or `afterAll` starts with: there
 * `testInfo.timeout` reads a test's timeout, not the hook's (#1077), so it cannot be the base.
 *
 * @param ms - The time the helper may take, in milliseconds.
 * @param hook - Whether a hook is running rather than a test.
 * @param given - In a hook, what an earlier call in the same hook added already; ignored in a
 *   test, whose timeout already holds it.
 */
function allowMore(ms: number, hook: boolean, given = 0): void {
  const info = test.info();
  const base = hook ? info.project.timeout : info.timeout;
  // 0 means no timeout at all.
  if (base > 0) {
    info.setTimeout(base + (hook ? given : 0) + ms);
  }
}

/** Where {@link startWorker} is called from. */
export interface WorkerOptions {
  /**
   * Whether the worker is started in a hook (`beforeAll`) and stopped in another (`afterAll`);
   * a test's body by default.
   */
  readonly hook?: boolean;
}

/**
 * How many workers the server counts as alive, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @returns The count of workers whose heartbeat is younger than the lease.
 */
async function workersAlive(request: APIRequestContext): Promise<number> {
  const response = await request.get("/api/v1/status", {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  await ensureOk("GET /api/v1/status", response);
  return ((await response.json()) as { workers_alive: number }).workers_alive;
}

/**
 * Starts a worker on the e2e server's database, with the server's own settings from
 * `playwright.server.config.ts`, and waits until the server counts it alive. The suite runs no
 * worker otherwise (Home's status box, a preview that stays queued); only a file whose work must
 * be carried out (`queries.spec.ts`, whose queries run, and `connection-tests.spec.ts`, whose
 * connection tests end) starts one, in its `beforeAll`, and stops it in its `afterAll`; `audit.spec.ts`
 * starts one inside the one test whose query must end. Stopped with SIGTERM,
 * the worker drains and removes its own heartbeat, so the server counts none again.
 *
 * `uv` starts `lakana-worker` as its child, so both run in a process group of their own
 * (`detached`), and every signal goes to the group: a SIGKILL after 30 s, or when the runner exits
 * without stopping it (an aborted run), ends the worker too, not only `uv`. A worker left behind
 * would take the next run's queued queries.
 *
 * The wait (`WORKER_START_MS`) and the stop (`WORKER_STOP_MS`, and a moment for the exit) are
 * added to the timeout of the test or hook that calls them, so a caller budgets only for its own
 * steps, and a slow start fails here, with the worker's log, rather than as the test's timeout
 * (#1077). In a test they are added to the test's timeout; a hook says so (`hook: true`), and
 * each hook then gets the project's timeout plus its part. The stop adds its part once, however
 * often it is called.
 *
 * @param request - The request context.
 * @param options - Where it is called from.
 * @param options.hook - Whether a hook starts it and another stops it; a test's body by default.
 * @returns A function that stops the worker and resolves once it has exited.
 * @throws {Error} when the worker cannot start, exits or is not alive within
 *   `WORKER_START_MS`, with the end of its log.
 */
export async function startWorker(
  request: APIRequestContext,
  { hook = false }: WorkerOptions = {},
): Promise<() => Promise<void>> {
  allowMore(WORKER_START_MS, hook);
  const server = serverConfig.webServer;
  const settings = (Array.isArray(server) ? server[0] : server)?.env ?? {};
  const worker = spawn("uv", ["run", "--frozen", "--python", "3.14", "lakana-worker"], {
    cwd: resolve(import.meta.dirname, "..", ".."),
    env: { ...process.env, ...settings },
    stdio: ["ignore", "ignore", "pipe"],
    detached: true,
  });
  let log = "";
  worker.stderr.on("data", (chunk: Buffer) => {
    log = `${log}${chunk.toString()}`.slice(-4_000);
  });
  // A spawn that fails (no `uv`) emits "error" and never "exit".
  let failed: Error | null = null;
  const exited = new Promise<void>((done) => {
    worker.once("exit", () => {
      done();
    });
    worker.once("error", (error) => {
      failed = error;
      done();
    });
  });
  const group = worker.pid;
  const signal = (name: NodeJS.Signals): void => {
    if (group === undefined) {
      return;
    }
    try {
      process.kill(-group, name);
    } catch {
      // The group has gone already.
    }
  };
  const reap = (): void => {
    signal("SIGKILL");
  };
  process.once("exit", reap);
  let stopping: Promise<void> | null = null;
  /**
   * Stops the worker, once: a second call waits for the first.
   *
   * @param given - What the running hook was given already: the start's part for a stop after
   *   a failed start in a hook.
   * @returns Resolves once the worker has exited.
   */
  const halt = (given: number): Promise<void> => {
    stopping ??= (async () => {
      // The kill comes after WORKER_STOP_MS; the group's exit after it takes a moment more.
      allowMore(WORKER_STOP_MS + 5_000, hook, given);
      signal("SIGTERM");
      const hard = setTimeout(reap, WORKER_STOP_MS);
      await exited;
      clearTimeout(hard);
      // `uv` waits for its child, but a child it left would still be in the group.
      reap();
      process.off("exit", reap);
    })();
    return stopping;
  };
  const stop = (): Promise<void> => halt(0);
  try {
    await expect
      .poll(
        () => {
          if (failed !== null) {
            throw new Error(`The worker could not start: ${failed.message}`);
          }
          if (worker.exitCode !== null) {
            throw new Error(`The worker stopped with ${String(worker.exitCode)}: ${log}`);
          }
          return workersAlive(request);
        },
        { timeout: WORKER_START_MS, intervals: [500] },
      )
      .toBeGreaterThan(0);
  } catch (error) {
    await halt(WORKER_START_MS);
    throw error;
  }
  return stop;
}

/**
 * Gives a person one action on the whole instance, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param principal - The person.
 * @param action - The action, such as `MANAGE_POLICY`.
 * @returns Resolves once the server answered.
 */
export function grantInstanceAction(
  request: APIRequestContext,
  principal: string,
  action: string,
): Promise<void> {
  return create(request, "/api/v1/grants", { principal, action, kind: "INSTANCE" });
}

/**
 * Creates a row filter, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param body - The row filter, as `POST /api/v1/row-filters` takes it.
 * @returns Resolves once the server answered.
 */
export function createRowFilter(request: APIRequestContext, body: object): Promise<void> {
  return create(request, "/api/v1/row-filters", body);
}

/**
 * Plans and applies an access file, as the bootstrap administrator, the way `lakana access
 * plan` and `apply` do.
 *
 * @param request - The request context.
 * @param text - The file.
 */
export async function applyAccessFile(request: APIRequestContext, text: string): Promise<void> {
  const headers = { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` };
  const planned = await request.post("/api/v1/access/plan", { headers, data: { text } });
  await ensureOk("POST /api/v1/access/plan", planned);
  const { fingerprint, problems } = (await planned.json()) as {
    fingerprint: string;
    problems: string[];
  };
  if (problems.length > 0) throw new Error(problems.join("\n"));
  const applied = await request.post("/api/v1/access/apply", {
    headers,
    data: { text, plan_fingerprint: fingerprint },
  });
  await ensureOk("POST /api/v1/access/apply", applied);
}

/**
 * Registers a repository, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param body - The repository, as `POST /api/v1/repositories` takes it.
 * @returns Resolves once the server answered.
 */
export function createRepository(request: APIRequestContext, body: object): Promise<void> {
  return create(request, "/api/v1/repositories", body);
}

/**
 * Starts a job's run as the bootstrap administrator; with no worker it stays queued.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param repository - The repository the job is in.
 * @param job - The job's name.
 * @returns Resolves once the server queued the run.
 */
export function startJobRun(
  request: APIRequestContext,
  environment: string,
  repository: string,
  job: string,
): Promise<void> {
  return create(request, `/api/v1/environments/${environment}/jobs/${job}/runs`, { repository });
}

/**
 * The names of the jobs an environment has, as the bootstrap administrator reads them.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @returns The names.
 */
export async function jobNames(request: APIRequestContext, environment: string): Promise<string[]> {
  const path = `/api/v1/environments/${environment}/jobs`;
  const response = await request.get(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  await ensureOk(`GET ${path}`, response);
  return ((await response.json()) as { items: { name: string }[] }).items.map((job) => job.name);
}

/** One audit event, as much of it as the tests read. */
export interface AuditEventRead {
  /** Its type. */
  readonly event_type: string;
  /** Its principal's name, or null. */
  readonly principal_name: string | null;
  /** Its fields. */
  readonly detail: Record<string, unknown>;
}

/**
 * Reads the newest page of the audit log as the bootstrap administrator's token.
 *
 * @param request - The request context.
 * @param query - The route's filters, such as `{ event_type: "ACTIVITY_VIEWED" }`.
 * @returns The events, newest first.
 */
export async function auditEvents(
  request: APIRequestContext,
  query: Record<string, string>,
): Promise<readonly AuditEventRead[]> {
  const response = await request.get("/api/v1/audit-events", {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
    params: query,
  });
  await ensureOk("GET /api/v1/audit-events", response);
  return ((await response.json()) as { items: AuditEventRead[] }).items;
}

/**
 * Creates a service account, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param name - Its name.
 */
export async function createServiceAccount(
  request: APIRequestContext,
  name: string,
): Promise<void> {
  await create(request, "/api/v1/principals", { name, type: "SERVICE_ACCOUNT" });
}

/** The SQL of one asset of a project version, as {@link recordVersionSources} records it. */
export interface VersionSource {
  /** The dotted table the asset builds; an asset of the version's manifest. */
  readonly table: string;
  /** Its file in the repository. */
  readonly path: string;
  /** Its SQL. */
  readonly sql: string;
}

/**
 * Records the SQL of assets of a recorded project version as a deploy that scanned them would:
 * each asset in the manifest gains its `path` and `sql`, the file is on the version's source map
 * with the tables it uses (its own only), and its text has a scan row with no finding, so the
 * content gate of "Defined in" shows it to a reader of the table. A deploy needs a git host and a
 * worker, which this suite has neither of; like {@link recordDeployHistory}, the rows are written
 * straight into the server's SQLite file, the columns those of `JobVersion`, `ProjectFileText`,
 * `ProjectFile` and `CredentialText` (`models/deploy.py`), and the key of a scanned text that of
 * `credential_scan.text_key`.
 *
 * @param environment - The environment.
 * @param commit - The version's commit, whole.
 * @param sources - The assets' files.
 */
export function recordVersionSources(
  environment: string,
  commit: string,
  sources: readonly VersionSource[],
): void {
  const sha256 = (text: string): string => createHash("sha256").update(text, "utf8").digest("hex");
  const database = serverDatabase();
  try {
    const version = database
      .prepare(
        `SELECT job_versions.id AS id, job_versions.manifest_json AS manifest FROM job_versions
           JOIN environments ON environments.id = job_versions.environment_id
         WHERE environments.name = ? AND job_versions.commit_sha = ?`,
      )
      .get(environment, commit) as { id: string; manifest: string };
    const manifest = JSON.parse(version.manifest) as { assets: { table: string }[] };
    manifest.assets = manifest.assets.map((asset) => {
      const source = sources.find((one) => one.table === asset.table);
      return source === undefined ? asset : { ...asset, path: source.path, sql: source.sql };
    });
    database
      .prepare("UPDATE job_versions SET manifest_json = ? WHERE id = ?")
      .run(JSON.stringify(manifest), version.id);
    for (const source of sources) {
      const digest = sha256(source.sql);
      database
        .prepare("INSERT OR IGNORE INTO project_file_texts (sha256, text) VALUES (?, ?)")
        .run(digest, source.sql);
      database
        .prepare(
          `INSERT INTO project_files (job_version_id, path_sha256, path, table_sha256, table_name,
             sha256, line, bytes, gate_tables, gate_raw, gate_version)
           VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, 0, 1)`,
        )
        .run(
          version.id,
          sha256(source.path),
          source.path,
          sha256(source.table),
          source.table,
          digest,
          Buffer.byteLength(source.sql, "utf8"),
          JSON.stringify([source.table]),
        );
      // The scan's row for the text as the manifest holds it: no value looks like a credential.
      database
        .prepare("INSERT OR IGNORE INTO credential_texts (sha256, spans) VALUES (?, '[]')")
        .run(sha256(`\0${source.sql}`));
    }
  } finally {
    database.close();
  }
}

/**
 * Creates a secret in an environment, bound to its use, as the bootstrap administrator. Its
 * values are a placeholder no screen ever shows: the interface reads a secret's name and state.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param name - The secret's name.
 * @param use - What it is bound to, such as `{ kind: "package_index", target: "corp" }`.
 * @param use.kind - `package_index`, `repository`, `connection` or `environment`.
 * @param use.target - The index's, repository's or connection's name; none for the environment.
 * @returns Resolves once the server answered.
 */
export function createSecret(
  request: APIRequestContext,
  environment: string,
  name: string,
  use: { readonly kind: string; readonly target?: string },
): Promise<void> {
  return create(request, `/api/v1/environments/${environment}/secrets`, {
    name,
    values: { username: "e2e", password: "placeholder" },
    use,
  });
}

/**
 * Registers a package index, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param body - The index, as `POST /api/v1/package-indexes` takes it.
 * @returns Resolves once the server answered.
 */
export function createPackageIndex(request: APIRequestContext, body: object): Promise<void> {
  return create(request, "/api/v1/package-indexes", body);
}

/**
 * Removes a package index, as the bootstrap administrator.
 *
 * @param request - The request context.
 * @param name - Its name.
 */
export async function deletePackageIndex(request: APIRequestContext, name: string): Promise<void> {
  const path = `/api/v1/package-indexes/${encodeURIComponent(name)}`;
  const response = await request.delete(path, {
    headers: { Authorization: `Bearer ${BOOTSTRAP_TOKEN}` },
  });
  await ensureOk(`DELETE ${path}`, response);
}

/** The sizes one arm of an A/B test had in one prediction table, as {@link recordModel} records them. */
interface RecordedArmSize {
  /** The dotted prediction table; it must exist. */
  readonly table: string;
  /** The arm's pointer. */
  readonly arm: string;
  /** The distinct entities the arm acted on. */
  readonly entities: number;
  /** The rows the arm acted on. */
  readonly rows: number;
}

/** What the newest version of a model was trained on, as {@link recordModel} records it. */
interface RecordedTraining {
  /** The features, in the model's order: name and type. */
  readonly features: readonly { readonly name: string; readonly type: string }[];
  /** The training sets: `[{parameter, spine, time, tables: [{table, key, time, columns}]}]`. */
  readonly training: readonly unknown[];
  /** The inputs by parameter: `{name, kind, snapshots: {table: snapshot}, version}`. */
  readonly inputs: Readonly<Record<string, unknown>>;
  /** The training set's profile, as the worker stores it (`Profile.to_json`); none when left out. */
  readonly profile?: { readonly parameter: string; readonly profile: unknown };
}

/** One drift result of the newest version, as a scoring run's worker writes it. */
interface RecordedDrift {
  /** The scoring run, 32 hex digits; results of one run share it. */
  readonly run: string;
  /** `feature` or `prediction`. */
  readonly kind: string;
  /** The feature or the prediction column. */
  readonly column: string;
  /** `ok`, `fired`, `no_history` or `no_metrics`. */
  readonly state: string;
  /** The dotted table the scoring asset writes; it must exist. */
  readonly table: string;
  /** The pointer the run scored the version through. */
  readonly pointer: string | null;
  /** The new values. */
  readonly observed: Readonly<Record<string, unknown>>;
  /** The usual values. */
  readonly band: Readonly<Record<string, unknown>>;
}

/** What {@link recordModel} records beside the versions. */
export interface RecordedModel {
  /** Where each pointer stands: the version by the pointer's name. */
  readonly pointers?: Readonly<Record<string, number>>;
  /** What the newest version was trained on, with its training profile. */
  readonly trained?: RecordedTraining;
  /** The newest version's drift results. */
  readonly drift?: readonly RecordedDrift[];
  /** A running A/B test: its name, its arms' shares in basis points, and one run's sizes. */
  readonly abTest?: {
    readonly name: string;
    readonly arms: Readonly<Record<string, number>>;
    readonly sizes: readonly RecordedArmSize[];
  };
}

/**
 * Stores a model: uploads `versions` versions of the artifact through the API (as
 * {@link uploadArtifact}), then records each as a trained model's version, what the newest was
 * trained on with its training profile and its drift results, the pointers where they stand and
 * a running A/B test with the sizes of one scoring run. Only a training run, a deploy, a scoring
 * run and the worker's drift write those rows, and this suite has no worker and no git host, so
 * they are written straight into the server's SQLite file, the columns those of
 * `MlModelVersion`, `MlModelPointer` (`models/ml_model.py`), `MlAbTest`, `MlAbTestRun`,
 * `DriftProfile` and `MlDriftResult`; the API reads them back as it would a trained model's.
 * Each table of the run's sizes is written by a task of its own, in one run.
 *
 * @param request - The request context.
 * @param environment - The environment.
 * @param model - The model's dotted name, such as `ml.churn`; its namespace must exist.
 * @param versions - How many versions; at least one.
 * @param recorded - The pointers and the test.
 * @returns Resolves once the model is recorded.
 */
export async function recordModel(
  request: APIRequestContext,
  environment: string,
  model: string,
  versions: number,
  recorded: RecordedModel = {},
): Promise<void> {
  for (let version = 1; version <= versions; version += 1) {
    await uploadArtifact(request, environment, model, {
      "model.skops": `weights of ${model}, version ${String(version)}`,
    });
  }
  const id = (): string => randomUUID().replaceAll("-", "");
  const database = serverDatabase();
  try {
    const artifact = tableId(database, environment, model);
    const environmentId = (
      database.prepare("SELECT id FROM environments WHERE name = ?").get(environment) as {
        id: string;
      }
    ).id;
    const now = sqliteTime(new Date());
    const trained = recorded.trained;
    let newest = "";
    for (let version = 1; version <= versions; version += 1) {
      const stored = database
        .prepare("SELECT id FROM artifact_versions WHERE artifact_id = ? AND version = ?")
        .get(artifact, version) as { id: string };
      const record = version === versions ? trained : undefined;
      newest = id();
      database
        .prepare(
          `INSERT INTO ml_model_versions (id, artifact_version_id, artifact_id, version, format,
             runs_code, library, library_version, model_class, features_json, training_json,
             inputs_json, restricted_json, params_json, metrics_json, created_at, tracking_due)
           VALUES (?, ?, ?, ?, 'skops', 0, 'scikit-learn', '1.7.2',
             'sklearn.linear_model.LogisticRegression', ?, ?, ?, '[]', '{}', ?, ?, 0)`,
        )
        .run(
          newest,
          stored.id,
          artifact,
          version,
          JSON.stringify(record?.features ?? []),
          JSON.stringify(record?.training ?? []),
          JSON.stringify(record?.inputs ?? {}),
          JSON.stringify({ auc: 0.8 + version / 100 }),
          now,
        );
    }
    if (trained?.profile !== undefined) {
      database
        .prepare(
          `INSERT INTO drift_profiles (id, environment_id, subject, table_id, model_version_id,
             parameter, state, attempts, reference, profile, created_at, done_at)
           VALUES (?, ?, 'training', ?, ?, ?, 'done', 1, 0, ?, ?, ?)`,
        )
        .run(
          id(),
          environmentId,
          artifact,
          newest,
          trained.profile.parameter,
          JSON.stringify(trained.profile.profile),
          now,
          now,
        );
    }
    for (const result of recorded.drift ?? []) {
      database
        .prepare(
          `INSERT INTO ml_drift_results (id, environment_id, artifact_id, model_version_id,
             version, pointer, run_id, task_run_id, table_id, scoring_set, kind, column_name,
             state, observed, band, snapshots, observed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)`,
        )
        .run(
          id(),
          environmentId,
          artifact,
          newest,
          versions,
          result.pointer,
          result.run,
          id(),
          tableId(database, environment, result.table),
          result.kind === "feature" ? "customers" : null,
          result.kind,
          result.column,
          result.state,
          JSON.stringify(result.observed),
          JSON.stringify({ ...result.band, reference: "training" }),
          now,
        );
    }
    for (const [pointer, version] of Object.entries(recorded.pointers ?? {})) {
      database
        .prepare(
          `INSERT INTO ml_model_pointers (id, environment_id, artifact_id, pointer, seq, version,
             job_version_id, commit_sha, deployed_by, set_at)
           VALUES (?, ?, ?, ?, 1, ?, ?, ?, NULL, ?)`,
        )
        .run(id(), environmentId, artifact, pointer, version, id(), "c".repeat(40), now);
    }
    const test = recorded.abTest;
    if (test !== undefined) {
      const testId = id();
      database
        .prepare(
          `INSERT INTO ml_ab_tests (id, environment_id, artifact_id, name, seq, arms,
             job_version_id, commit_sha, deployed_by, started_at)
           VALUES (?, ?, ?, ?, 1, ?, ?, ?, NULL, ?)`,
        )
        .run(
          testId,
          environmentId,
          artifact,
          test.name,
          JSON.stringify(test.arms),
          id(),
          "c".repeat(40),
          now,
        );
      const run = id();
      const tasks = new Map<string, string>();
      for (const size of test.sizes) {
        const task = tasks.get(size.table) ?? id();
        tasks.set(size.table, task);
        database
          .prepare(
            `INSERT INTO ml_ab_test_runs (id, ab_test_id, run_id, task_run_id, table_id, arm,
               entities, rows, recorded_at, seq)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)`,
          )
          .run(
            id(),
            testId,
            run,
            task,
            tableId(database, environment, size.table),
            size.arm,
            size.entities,
            size.rows,
            now,
          );
      }
    }
  } finally {
    database.close();
  }
}
