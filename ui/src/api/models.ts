/**
 * The calls of the Models area: the models of an environment, a model with its versions and
 * pointers, the moves of a pointer, a model's A/B tests with their history and group sizes, a
 * version's training profile and a model's drift results, the same routes `lakana model
 * list|show`, `model version list|show`, `model pointer list|history`, `model ab-test
 * list|show|history|run list`, `model profile show` and `model drift list` use, and the comparison tables of a model. Every one is a read; nothing
 * in the area changes a model.
 *
 * @packageDocumentation
 */
import type { StoredVersionOut } from "./artifacts";
import { api } from "./client";
import { listEnvironments } from "./environments";
import { environmentPath, pageQuery, withQuery, type CursorPage } from "./manage";
import type { ColumnProfileOut } from "./profiles";
import type { DefinedByOut } from "./table";

/** What the version and drift reads keep whole: the snapshot ids, 64-bit integers. */
const EXACT = { exactIntegerMaps: ["snapshots"] } as const;

/** The size of a page of a model's versions and pointers: a model has few, so one page holds most. */
const LONG_PAGE = 1000;

/** A model, by its environment, its dotted namespace and its name. */
export interface ModelRef {
  /** The environment. */
  readonly environment: string;
  /** The dotted namespace. */
  readonly namespace: string;
  /** The model's name. */
  readonly name: string;
}

/**
 * The state of a model version's newest scoring run; an open list: a newer server may send one
 * the interface does not know, which it shows as sent.
 */
export type DriftState = "fired" | "no_metrics" | "no_history" | "ok";

/** How a model version's newest scoring run compared, in one line. */
export interface ModelDriftSummaryOut {
  /** The state of the run's results that most needs a look. */
  readonly state: DriftState;
  /** How many of its columns fired. */
  readonly fired: number;
  /** When its newest result was judged. */
  readonly checked_at: string;
  /** The scoring run; null for a task token. */
  readonly run_id: string | null;
  /** The model version the run scored; null from an older server. */
  readonly version?: number | null;
}

/** A model, as the list and a lookup show it. */
export interface ModelOut {
  /** The model's name. */
  readonly name: string;
  /** The dotted namespace. */
  readonly namespace: string;
  /** Its artifact's id. */
  readonly uuid: string;
  /** The highest live version; null while it has none. */
  readonly current_version: number | null;
  /** How many versions it has had, deleted ones included. */
  readonly versions: number;
  /** The format of its newest version; null before the first. */
  readonly latest_format: string | null;
  /** How many live versions run code when loaded (pickle). */
  readonly runs_code_versions: number;
  /** The deployed project file that declares it; null when none does. */
  readonly defined_by?: DefinedByOut | null;
  /** Each standing pointer, by name, to the version it names. */
  readonly pointers: Readonly<Record<string, number>>;
  /** When its current version was stored; null while it has none. */
  readonly trained_at?: string | null;
  /** How it drifts; null when none of the versions it is judged by was scored. */
  readonly drift?: ModelDriftSummaryOut | null;
}

/** One feature of a model version. */
interface ModelFeatureOut {
  /** The column's name. */
  readonly name: string;
  /** Its type in the training data; null when not known. */
  readonly type: string | null;
}

/** One feature table of a training set. */
interface ModelTrainingTableOut {
  /** Its dotted name. */
  readonly table: string;
  /** The entity key columns it was joined on. */
  readonly key: readonly string[];
  /** Its event-time column; null for a table that keeps history. */
  readonly time: string | null;
  /** The columns taken from it. */
  readonly columns: readonly string[];
}

/** One training set of a model version. */
interface ModelTrainingSetOut {
  /** The function parameter that received it. */
  readonly parameter: string;
  /** The spine's dotted name. */
  readonly spine: string;
  /** The spine's time column. */
  readonly time: string;
  /** Its feature tables the reader may read. */
  readonly tables: readonly ModelTrainingTableOut[];
}

/** One input of the asset that trained a model version. */
interface ModelInputOut {
  /** The function parameter. */
  readonly parameter: string;
  /** The input's dotted name. */
  readonly name: string;
  /** `table`, `artifact` or `training_set`. */
  readonly kind: string;
  /** Each table its reads saw, to the snapshot read: as text, every digit kept. */
  readonly snapshots: Readonly<Record<string, string | null>>;
  /** The artifact version read, for an artifact input. */
  readonly version: number | null;
}

/** One version of a model with its training record, filtered for the reader. */
export interface ModelVersionOut extends StoredVersionOut {
  /** `skops`, `skops-arrow`, `lightgbm`, `xgboost` or `pickle`; an open list. */
  readonly format: string;
  /** Whether loading the file runs code it carries. */
  readonly runs_code: boolean;
  /** The library that made it. */
  readonly library: string | null;
  /** That library's version. */
  readonly library_version: string | null;
  /** The model's class. */
  readonly model_class: string | null;
  /** The columns it takes, in order; empty in a listing. */
  readonly features: readonly ModelFeatureOut[];
  /** Its training sets the reader may see. */
  readonly training_sets: readonly ModelTrainingSetOut[];
  /** The training asset's inputs the reader may see. */
  readonly inputs: readonly ModelInputOut[];
  /** The tables a row filter or column mask applied to; empty unless the reader may see policies. */
  readonly restricted: readonly string[];
  /** Its params. */
  readonly params: Readonly<Record<string, string | number | boolean>>;
  /** Its metrics, in the order the training asset logged them. */
  readonly metrics: Readonly<Record<string, number>>;
  /** Whether its params and metrics are rows of the model's tables; null for an old version. */
  readonly tracked: boolean | null;
  /** The pointers that name this version now. */
  readonly pointers: readonly string[];
  /** How its newest scoring run compared; null when it has no drift results. */
  readonly drift: ModelDriftSummaryOut | null;
}

/** A pointer to a model version, as it stands in one environment. */
export interface ModelPointerOut {
  /** Its name, such as `champion`. */
  readonly pointer: string;
  /** The version it names. */
  readonly version: number;
  /** When the deploy that set it ran. */
  readonly set_at: string;
  /** That deploy's commit. */
  readonly commit_sha: string;
  /** Who ran it; null once that principal is deleted, and for a task token. */
  readonly deployed_by: string | null;
  /** The project version that deploy made current; null for a task token. */
  readonly project_version_id: string | null;
}

/** How a pointer changed; an open list. */
type PointerChange = "set" | "moved" | "claimed" | "removed";

/** One move of a pointer. */
export interface ModelPointerMoveOut {
  /** The pointer's name. */
  readonly pointer: string;
  /** The version it named before; null when it did not stand. */
  readonly from: number | null;
  /** The version it named after; null when it was removed. */
  readonly to: number | null;
  /** How it changed. */
  readonly change: PointerChange;
  /** When the move was made. */
  readonly at: string;
  /** The commit the move came with; null for an undeploy. */
  readonly commit_sha: string | null;
  /** Who made it; null once that principal is deleted, and for a task token. */
  readonly deployed_by: string | null;
  /** The project version the move came with; null for an undeploy and a task token. */
  readonly project_version_id: string | null;
}

/** The state of an A/B test; an open list. */
export type AbTestStatus = "running" | "ended";

/** How an A/B test changed; an open list. */
type AbTestChange = "started" | "share_changed" | "ended" | "resumed";

/** How many entities and rows one scoring run acted on in one arm, in one prediction table. */
interface AbTestArmSizeOut {
  /** The arm's pointer. */
  readonly arm: string;
  /** The prediction table's dotted name. */
  readonly table: string;
  /** The distinct keys of the arm's acted-on rows. */
  readonly entities: number;
  /** The arm's acted-on rows. */
  readonly rows: number;
}

/** The group sizes of an A/B test's newest scoring run the reader may see. */
interface AbTestSizesOut {
  /** The run; null for a task token. */
  readonly run_id: string | null;
  /** When the worker recorded it. */
  readonly recorded_at: string;
  /** Each arm of each prediction table the reader may read. */
  readonly arms: readonly AbTestArmSizeOut[];
}

/** An A/B test of a model in one environment. */
export interface AbTestOut {
  /** The test's name. */
  readonly name: string;
  /** Whether scoring runs split by it. */
  readonly status: AbTestStatus;
  /** Its arms, pointer to share in basis points (`1000` is 10 %). */
  readonly arms: Readonly<Record<string, number>>;
  /** When the deploy that first started it ran. */
  readonly started_at: string;
  /** That deploy's commit. */
  readonly started_commit: string;
  /** Who ran it; null once that principal is deleted, and for a task token. */
  readonly started_by: string | null;
  /** When it ended; null while it runs. */
  readonly ended_at: string | null;
  /** The newest run's group sizes the reader may see; null when there is none. */
  readonly sizes: AbTestSizesOut | null;
  /** How many prediction tables of the test the reader may not read. */
  readonly hidden_tables: number;
}

/** One change of an A/B test. */
export interface AbTestHistoryEntryOut {
  /** How it changed. */
  readonly change: AbTestChange;
  /** Its arms before; null when it did not stand. */
  readonly before: Readonly<Record<string, number>> | null;
  /** Its arms after; null when it ended. */
  readonly after: Readonly<Record<string, number>> | null;
  /** The share of entities, in basis points, whose arm the change moved. */
  readonly moved_share: number;
  /** When the deploy ran. */
  readonly at: string;
  /** Its commit; null for an undeploy. */
  readonly commit_sha: string | null;
  /** Who ran it. */
  readonly deployed_by: string | null;
}

/** The size of one arm of one scoring run of an A/B test, in one prediction table. */
export interface AbTestRunOut {
  /** The run; null for a task token. */
  readonly run_id: string | null;
  /** When the worker recorded it. */
  readonly recorded_at: string;
  /** The prediction table's dotted name. */
  readonly table: string;
  /** The arm's pointer. */
  readonly arm: string;
  /** The distinct keys of the arm's acted-on rows. */
  readonly entities: number;
  /** The arm's acted-on rows. */
  readonly rows: number;
}

/** A page of an A/B test's run sizes, with the number of prediction tables left out. */
export interface AbTestRunPage extends CursorPage<AbTestRunOut> {
  /** How many prediction tables of the test the reader may not read. */
  readonly hiddenTables: number;
}

/** What the list of models is filtered by, and where its page starts. */
export interface ModelFilter {
  /** Only this dotted namespace. */
  readonly namespace?: string;
  /** Only models whose dotted name holds this text. */
  readonly q?: string;
  /** The cursor of the page; none for the first. */
  readonly cursor?: string | null;
  /** The most models on the page; 100 when absent, at most 1000. */
  readonly limit?: number;
}

/** A list page as the model routes answer it. */
interface PageOut<T> {
  readonly items: readonly T[];
  readonly next_cursor: string | null;
}

/**
 * The path of a model, or of one of its parts.
 *
 * @param ref - The model.
 * @param suffix - What follows it, such as `/versions`.
 * @returns The path, every part encoded.
 */
function modelApiPath(ref: ModelRef, suffix = ""): string {
  const namespace = encodeURIComponent(ref.namespace);
  const name = encodeURIComponent(ref.name);
  return environmentPath(ref.environment, `/namespaces/${namespace}/models/${name}${suffix}`);
}

/**
 * Reads one page of a model's list.
 *
 * @template T - A row.
 * @param path - The list's path.
 * @param cursor - The cursor; null for the first page.
 * @param size - The page's size; the shared one when left out.
 * @returns The page.
 */
async function readPage<T>(
  path: string,
  cursor: string | null,
  size?: number,
): Promise<CursorPage<T>> {
  const query = pageQuery(cursor);
  if (size !== undefined) {
    query.set("limit", String(size));
  }
  const page = await api.request<PageOut<T>>("GET", withQuery(path, query));
  return { items: page.items, nextCursor: page.next_cursor };
}

/**
 * Reads one page of the models of an environment the reader may read, by namespace and name. A
 * cursor belongs to its filter: a new namespace or text starts again without one.
 *
 * @param environment - The environment.
 * @param filter - The namespace, the text and the cursor.
 * @returns The page.
 * @throws {ApiError} for a refusal.
 */
export async function listModels(
  environment: string,
  filter: ModelFilter,
): Promise<CursorPage<ModelOut>> {
  const query = pageQuery(null);
  if (filter.limit !== undefined) {
    query.set("limit", String(filter.limit));
  }
  if (filter.namespace !== undefined && filter.namespace !== "") {
    query.set("namespace", filter.namespace);
  }
  if (filter.q !== undefined && filter.q !== "") {
    query.set("q", filter.q);
  }
  if (filter.cursor != null) {
    query.set("cursor", filter.cursor);
  }
  const page = await api.request<PageOut<ModelOut>>(
    "GET",
    withQuery(environmentPath(environment, "/models"), query),
  );
  return { items: page.items, nextCursor: page.next_cursor };
}

/** The longest text the models list takes as `q`. */
export const MAX_Q = 255;

/** The most models one page of the list holds, the route's own limit. */
const LONGEST_MODELS_PAGE = 1000;

/** The most pages `isModel` reads before it gives up, so a list that never ends stops. */
const MOST_MODEL_PAGES = 10;

/**
 * Compares two names by code point, as the server sorts them (not by UTF-16 unit).
 *
 * @param a - One name.
 * @param b - The other.
 * @returns Below zero when `a` sorts first, zero when equal, above zero when `b` does.
 */
function byCodePoint(a: string, b: string): number {
  // UTF-8 keeps the order of code points, byte by byte.
  const encoder = new TextEncoder();
  const left = encoder.encode(a);
  const right = encoder.encode(b);
  for (const [i, byte] of left.entries()) {
    const other = right[i];
    if (other === undefined) return 1;
    if (byte !== other) return byte - other;
  }
  return left.length - right.length;
}

/**
 * Whether an artifact the reader opened is a model, asked so that no answer is an error: the
 * models of its namespace whose dotted name holds its own, read only in an environment the
 * reader may list. The server matches the text without regard to case but sorts by code point,
 * so names such as `Churn_a` or a legacy `a.x.churn` may come before the exact name: the pages
 * are read on until it is found, the list ends, or a name sorts past it (at most ten pages of a
 * thousand). A namespace with a legacy dot inside one part is split by the route into other
 * parts, so its models get no answer here, and false is returned.
 *
 * @param ref - The artifact.
 * @returns True when it is a model the list shows.
 * @throws {ApiError} for a refusal.
 */
export async function isModel(ref: ModelRef): Promise<boolean> {
  const q = `${ref.namespace}.${ref.name}`;
  const readable = await listEnvironments();
  if (q.length > MAX_Q || !readable.some((choice) => choice.name === ref.environment)) {
    return false;
  }
  let cursor: string | null = null;
  for (let read = 0; read < MOST_MODEL_PAGES; read += 1) {
    const page = await listModels(ref.environment, {
      namespace: ref.namespace,
      q,
      cursor,
      limit: LONGEST_MODELS_PAGE,
    });
    if (page.items.some((model) => model.namespace === ref.namespace && model.name === ref.name)) {
      return true;
    }
    const last = page.items.at(-1);
    if (page.nextCursor === null || last === undefined || byCodePoint(last.name, ref.name) > 0) {
      return false;
    }
    cursor = page.nextCursor;
  }
  return false;
}

/**
 * Reads a model.
 *
 * @param ref - The model.
 * @returns The model.
 * @throws {ApiError} for a refusal: 403 alike whether or not the model exists.
 */
export function getModel(ref: ModelRef): Promise<ModelOut> {
  return api.request<ModelOut>("GET", modelApiPath(ref));
}

/**
 * Reads one page of a model's versions, newest first, deleted ones included.
 *
 * @param ref - The model.
 * @param cursor - The cursor; null for the first page.
 * @returns The page.
 * @throws {ApiError} for a refusal.
 */
export function listModelVersions(
  ref: ModelRef,
  cursor: string | null,
): Promise<CursorPage<ModelVersionOut>> {
  return readPage(modelApiPath(ref, "/versions"), cursor, LONG_PAGE);
}

/**
 * Reads one version of a model with its whole record.
 *
 * @param ref - The model.
 * @param version - The number, or `current` for the highest live version.
 * @returns The version.
 * @throws {ApiError} for a refusal: 403 alike whether or not the version exists.
 */
export function getModelVersion(
  ref: ModelRef,
  version: number | "current",
): Promise<ModelVersionOut> {
  return api.request<ModelVersionOut>(
    "GET",
    modelApiPath(ref, `/versions/${String(version)}`),
    undefined,
    EXACT,
  );
}

/**
 * Reads the pointers that stand on a model, by name: one page holds every pointer a model has.
 *
 * @param ref - The model.
 * @returns The page.
 * @throws {ApiError} for a refusal.
 */
export function listPointers(ref: ModelRef): Promise<CursorPage<ModelPointerOut>> {
  return readPage(modelApiPath(ref, "/pointers"), null, LONG_PAGE);
}

/**
 * Reads one page of the moves of a pointer, newest first.
 *
 * @param ref - The model.
 * @param pointer - The pointer's name.
 * @param cursor - The cursor; null for the first page.
 * @returns The page.
 * @throws {ApiError} for a refusal.
 */
export function pointerHistory(
  ref: ModelRef,
  pointer: string,
  cursor: string | null,
): Promise<CursorPage<ModelPointerMoveOut>> {
  return readPage(modelApiPath(ref, `/pointers/${encodeURIComponent(pointer)}/history`), cursor);
}

/**
 * Reads one page of a model's A/B tests, the newest started first.
 *
 * @param ref - The model.
 * @param cursor - The cursor; null for the first page.
 * @param status - Only the tests in this state; every test when left out.
 * @returns The page.
 * @throws {ApiError} for a refusal.
 */
export async function listAbTests(
  ref: ModelRef,
  cursor: string | null,
  status?: AbTestStatus,
): Promise<CursorPage<AbTestOut>> {
  const query = pageQuery(cursor);
  if (status !== undefined) {
    query.set("status", status);
  }
  const page = await api.request<PageOut<AbTestOut>>(
    "GET",
    withQuery(modelApiPath(ref, "/ab-tests"), query),
  );
  return { items: page.items, nextCursor: page.next_cursor };
}

/**
 * Reads an A/B test.
 *
 * @param ref - The model.
 * @param test - The test's name.
 * @returns The test.
 * @throws {ApiError} for a refusal: 403 alike whether or not the test exists.
 */
export function getAbTest(ref: ModelRef, test: string): Promise<AbTestOut> {
  return api.request<AbTestOut>("GET", modelApiPath(ref, `/ab-tests/${encodeURIComponent(test)}`));
}

/**
 * Reads one page of the changes of an A/B test, newest first.
 *
 * @param ref - The model.
 * @param test - The test's name.
 * @param cursor - The cursor; null for the first page.
 * @returns The page.
 * @throws {ApiError} for a refusal.
 */
export function abTestHistory(
  ref: ModelRef,
  test: string,
  cursor: string | null,
): Promise<CursorPage<AbTestHistoryEntryOut>> {
  return readPage(modelApiPath(ref, `/ab-tests/${encodeURIComponent(test)}/history`), cursor);
}

/**
 * Reads one page of the group sizes of an A/B test's scoring runs, newest recorded first, with
 * the number of prediction tables the reader may not read.
 *
 * @param ref - The model.
 * @param test - The test's name.
 * @param cursor - The cursor; null for the first page.
 * @returns The page.
 * @throws {ApiError} for a refusal.
 */
export async function abTestRuns(
  ref: ModelRef,
  test: string,
  cursor: string | null,
): Promise<AbTestRunPage> {
  const path = modelApiPath(ref, `/ab-tests/${encodeURIComponent(test)}/runs`);
  const page = await api.request<PageOut<AbTestRunOut> & { readonly hidden_tables: number }>(
    "GET",
    withQuery(path, pageQuery(cursor)),
  );
  return { items: page.items, nextCursor: page.next_cursor, hiddenTables: page.hidden_tables };
}

/** The kind of a comparison table; an open list. */
type ComparisonKind = "metrics" | "groups";

/** A table downstream of a model that holds a comparison of its predictions. */
export interface ModelComparisonOut {
  /** The table's dotted name. */
  readonly table: string;
  /** `metrics` (`lakana.compare`) or `groups` (`lakana.compare_groups`); an open list. */
  readonly kind: ComparisonKind;
  /** The columns it is grouped by, in schema order; for `groups` the group column is among them. */
  readonly by: readonly string[];
  /** All its columns, in schema order. */
  readonly columns: readonly string[];
}

/** A model's comparison tables, and whether the server's search stopped at its cap. */
export interface ModelComparisons {
  /** The tables the reader may read, by name. */
  readonly items: readonly ModelComparisonOut[];
  /** Whether more tables lay downstream than the server examines (50). */
  readonly truncated: boolean;
}

/**
 * Reads the tables downstream of a model that hold a comparison of its predictions, found by
 * the server by lineage and shape as the reader: one page holds them all.
 *
 * @param ref - The model.
 * @returns The tables and whether the search was cut.
 * @throws {ApiError} for a refusal: 403 alike whether or not the model exists.
 */
export async function listComparisons(ref: ModelRef): Promise<ModelComparisons> {
  const query = pageQuery(null);
  query.set("limit", String(LONG_PAGE));
  const page = await api.request<PageOut<ModelComparisonOut> & { readonly truncated: boolean }>(
    "GET",
    withQuery(modelApiPath(ref, "/comparisons"), query),
  );
  return { items: page.items, truncated: page.truncated };
}

/** The kind of a drift result; an open list. */
type DriftKind = "feature" | "prediction";

/** How one column of a version's scoring run compared with what it is judged against. */
export interface ModelDriftOut {
  /** The result's id. */
  readonly id: string;
  /** The model version judged. */
  readonly version: number;
  /** The pointer the run scored the version through, when it recorded one. */
  readonly pointer: string | null;
  /** The scoring run; null for a task token. */
  readonly run_id: string | null;
  /** `feature` or `prediction`. */
  readonly kind: DriftKind;
  /** The feature or the prediction column. */
  readonly column: string;
  /** The segment's values of a prediction column split by `by:`; null without `by:`. */
  readonly segment: Readonly<Record<string, unknown>> | null;
  /** The state, as the Health tab's drift words name it. */
  readonly state: DriftState;
  /** The measure that fired, else the one judged; null when nothing was judged. An open list. */
  readonly measure: string | null;
  /** The new values; with `no_metrics`, `reason` says why. */
  readonly observed: Readonly<Record<string, unknown>> | null;
  /** The usual values and the thresholds; null when nothing was compared. */
  readonly band: Readonly<Record<string, unknown>> | null;
  /** A fired result's alert; null otherwise. */
  readonly alert: string | null;
  /** The table the scoring asset writes; null when it writes none or the reader may not read it. */
  readonly table: string | null;
  /** The scoring set's parameter of a feature result; null for a prediction one. */
  readonly scoring_set: string | null;
  /**
   * The snapshot of each table the scoring read or wrote, of the tables the reader may read: as
   * text, every digit kept.
   */
  readonly snapshots: Readonly<Record<string, string | null>>;
  /** When it was judged. */
  readonly observed_at: string;
}

/** Which of a model's drift results to read; each one left out does not filter. */
export interface DriftFilter {
  /** Only this version's results. */
  version?: number;
  /** Only `feature` or only `prediction` results. */
  kind?: string;
  /** Only this feature or prediction column. */
  column?: string;
  /** Only results in this state. */
  state?: string;
  /** Only this scoring run's results. */
  runId?: string;
  /** How far back, in days; the server's 30 when left out. */
  days?: number;
}

/** The state of a version's training profile; an open list. */
type ProfileState = "ready" | "due" | "failed" | "none";

/** The profile of one training set of a model version. */
export interface ModelTrainingProfileOut {
  /** The training set's parameter. */
  readonly parameter: string;
  /** The rows profiled; null when the stored profile cannot be read. */
  readonly rows: number | null;
  /** The rows the values come from; null when every row was read. */
  readonly sampled: number | null;
  /** The features. */
  readonly columns: readonly ColumnProfileOut[];
}

/** A model version's training profile: what its features held when it was trained. */
export interface ModelProfileOut {
  /** The version. */
  readonly version: number;
  /** Whether it is ready, due, failed, or none for a version trained before profiles were kept. */
  readonly state: ProfileState;
  /** When the newest training set was profiled; null before. */
  readonly profiled_at: string | null;
  /** The profiled training sets, by parameter. */
  readonly training_sets: readonly ModelTrainingProfileOut[];
}

/**
 * Reads a model version's training profile, frozen when the version was stored.
 *
 * @param ref - The model.
 * @param version - The number, or `current` for the highest live version.
 * @returns The profile.
 * @throws {ApiError} for a refusal: 403 alike whether or not the version exists.
 */
export function getVersionProfile(
  ref: ModelRef,
  version: number | "current",
): Promise<ModelProfileOut> {
  return api.request<ModelProfileOut>(
    "GET",
    modelApiPath(ref, `/versions/${String(version)}/profile`),
  );
}

/**
 * Reads one page of a model's drift results, newest judged first.
 *
 * @param ref - The model.
 * @param filter - The version, kind, column, state, run and days to read.
 * @param cursor - The cursor; null for the first page. A cursor belongs to its filter.
 * @param size - The most results on the page; 100 when left out, at most 1000.
 * @returns The page.
 * @throws {ApiError} for a refusal: 403 alike whether or not the model exists.
 */
export async function listDrift(
  ref: ModelRef,
  filter: DriftFilter,
  cursor: string | null = null,
  size?: number,
): Promise<CursorPage<ModelDriftOut>> {
  const query = pageQuery(null);
  if (size !== undefined) {
    query.set("limit", String(size));
  }
  const fields: readonly [string, string | number | undefined][] = [
    ["version", filter.version],
    ["kind", filter.kind],
    ["column", filter.column],
    ["state", filter.state],
    ["run_id", filter.runId],
    ["days", filter.days],
  ];
  for (const [name, value] of fields) {
    if (value !== undefined) {
      query.set(name, String(value));
    }
  }
  if (cursor !== null) {
    query.set("cursor", cursor);
  }
  const page = await api.request<PageOut<ModelDriftOut>>(
    "GET",
    withQuery(modelApiPath(ref, "/drift"), query),
    undefined,
    EXACT,
  );
  return { items: page.items, nextCursor: page.next_cursor };
}
