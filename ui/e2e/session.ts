/**
 * The session routes, stubbed with `page.route`, so the interface runs against `vite preview`
 * without a server.
 *
 * @packageDocumentation
 */
import { expect, type Locator, type Page } from "@playwright/test";

import type { GraphNodeOut, GraphOut } from "../src/api";
import { stubNow } from "./clock";
import { runAxe } from "./axe";
import { listPage } from "./listPage";

/** The session of a signed-in administrator, as `GET /api/v1/sign-in/session` answers it. */
export const ADMIN_SESSION = {
  name: "admin",
  display_name: null,
  type: "USER",
  via: "passkey",
  step_up_until: null,
  needs_passkey: false,
  offer_passkey: false,
  absolute_expires_at: "2099-01-01T00:00:00Z",
};

/** What `GET /api/v1/whoami` answers for the administrator, with Automatic as the text language. */
export const ADMIN_WHOAMI = {
  name: "admin",
  type: "USER",
  task_token: null,
  ci_token: null,
  language: null,
  admin: true,
  has_access: true,
  may_deploy: true,
  secret_environments: ["dev", "prod"],
  manage_policy: true,
  reads_environments: true,
  instance_actions: ["MANAGE_ENVIRONMENT", "MANAGE_REPOSITORY", "MANAGE_PACKAGE_INDEX"],
  managed_environments: ["dev", "prod"],
  picture: "e1",
};

/** The session lengths as a new instance has them. */
const SIGN_IN_SETTINGS = {
  idle_timeout_minutes: 720,
  absolute_lifetime_minutes: 10080,
  bounds: {
    idle_timeout_minutes_min: 15,
    idle_timeout_minutes_max: 1440,
    absolute_lifetime_minutes_min: 60,
    absolute_lifetime_minutes_max: 43200,
    token_max_days_min: 1,
    token_max_days_max: 365,
  },
  default_token_days: 90,
  person_token_max_days: 90,
  service_account_token_max_days: 90,
  allow_no_expiry: false,
};

const AT = "2026-11-10T08:00:00Z";

/** The failed run of `daily_sales` that Home's "Needs your attention" names (`jobs.ts` answers it). */
export const FAILED_RUN_ID = "8a1f4c2e-6b3d-4e5f-9a7b-0c1d2e3f4a5b";

/** What Home reads, for an administrator of a team's instance in its first weeks. */
const HOME: Record<string, unknown> = {
  "/api/v1/status": {
    state: "degraded",
    causes: ["worker_lost"],
    workers_alive: 1,
    workers_total: 2,
    detail: {
      slots_busy: 1,
      slots_total: 2,
      memory_used_bytes: 1288490188,
      memory_limit_bytes: 4294967296,
      workers: [],
      update: { check: "ok", newer_version: "0.24.0", checked_at: "2026-07-23T06:12:00Z" },
    },
  },
  "/api/v1/home/get-started": {
    audience: "admin",
    local: false,
    steps: [
      { id: "connect_repository", done: true },
      { id: "invite_team", done: false },
      { id: "add_passkey", done: true },
      { id: "deploy_project", done: false },
      { id: "ci_deploy", done: false },
    ],
    hidden: false,
    complete: false,
  },
  "/api/v1/home/attention": {
    items: [
      {
        kind: "run_failed",
        environment: "prod",
        title: "daily_sales",
        ref: FAILED_RUN_ID,
        at: AT,
        count: 1,
        since: null,
      },
      {
        kind: "deploy_failed",
        environment: "prod",
        title: "analytics",
        ref: "5d0c9a1e-7f2b-4c3d-8e9f-0a1b2c3d4e5f",
        at: AT,
        count: 2,
        since: "2026-11-09T08:00:00Z",
      },
      {
        kind: "table_late",
        environment: "prod",
        title: "gold.station_ranking",
        ref: "gold.station_ranking",
        at: AT,
        count: 1,
        since: null,
      },
      {
        kind: "worker_lost",
        environment: null,
        title: "worker-2.internal",
        ref: "w-2",
        at: AT,
        count: 1,
        since: null,
      },
    ],
    next_cursor: null,
  },
  "/api/v1/home/work": {
    repositories: [
      {
        name: "analytics",
        environments: [{ environment: "dev", last_deploy_status: "succeeded", last_deploy_at: AT }],
      },
    ],
    jobs: [
      {
        environment: "dev",
        repository: "analytics",
        job: "daily_sales",
        last_run_status: "succeeded",
        last_run_at: AT,
      },
    ],
  },
  "/api/v1/principals/admin/interface-state": {
    tour_seen: true,
    get_started_hidden: false,
    update_note_seen: "0.22.0",
  },
  "/api/v1/principals/admin/recent": listPage([
    { kind: "table", environment: "prod", ref: "gold.station_ranking", opened_at: AT },
  ]),
  "/api/v1/info": { version: "0.23.0" },
  // Settings › Status reads it while the status answers the detail.
  "/api/v1/scheduler": {
    holder: "lakana-server-1",
    heartbeat_at: AT,
    active_runs: 2,
    pending: 1,
    ready: 0,
    running: 1,
  },
};

/** What an administrator may do on each namespace of the tree. */
const PLACE_ACTIONS = ["create_namespace", "create_external_table", "drop"];

/** What the Catalog reads besides the list: a tree of two environments and an empty namespace. */
const CATALOG: Record<string, unknown> = {
  "/api/v1/environments/prod": { name: "prod", is_protected: false },
  "/api/v1/environments/prod/dropped-tables": {
    items: [
      {
        name: "fact_returns",
        namespace: "gold.sales",
        uuid: "5c1d7e90-2f3a-4b6c-9d8e-0a1b2c3d4e5f",
        kind: "TABLE",
        dropped_at: "2026-11-14T09:30:00Z",
        purge_after: "2026-11-21T09:30:00Z",
        restorable: true,
        actions: ["undrop"],
      },
      {
        name: "old_totals",
        namespace: "gold",
        uuid: "7e2f9a41-3b5c-4d6e-8f70-1a2b3c4d5e6f",
        kind: "TABLE",
        dropped_at: "2026-10-01T09:30:00Z",
        purge_after: "2026-10-08T09:30:00Z",
        restorable: false,
        actions: ["undrop"],
      },
    ],
    next_cursor: null,
  },
  "/api/v1/tables/tree": {
    count: 4,
    environments: [
      {
        name: "dev",
        count: 1,
        actions: ["create_namespace"],
        namespaces: [{ path: "gold", count: 1, actions: PLACE_ACTIONS }],
      },
      {
        name: "prod",
        count: 3,
        actions: ["create_namespace"],
        namespaces: [
          { path: "gold", count: 3, actions: PLACE_ACTIONS },
          { path: "gold.sales", count: 1, actions: PLACE_ACTIONS },
          { path: "bronze", count: 0, actions: PLACE_ACTIONS },
        ],
      },
    ],
  },
};

/** The path of the list, which answers by its query (see {@link tablesAnswer}). */
const TABLES = "/api/v1/tables";

/**
 * A row of the list.
 *
 * @param row - The fields that differ from a table in prod.gold nobody has judged.
 * @returns The row as the server sends it.
 */
function tableRow(row: Record<string, unknown>): Record<string, unknown> {
  return {
    environment: "prod",
    namespace: "gold",
    uuid: "5d0c7a1e-3f51-4a0e-9b0e-2a6f4c1d8e11",
    kind: "TABLE",
    model_kind: null,
    state: "published",
    owner: { name: "kim.schulz", kind: "USER" },
    created_at: "2026-10-01T08:00:00Z",
    row_count: 48210,
    size_bytes: 83900000,
    last_write_at: "2026-11-09T06:00:00Z",
    last_read_at: "2026-11-10T07:30:00Z",
    readers_7d: 4,
    health_summary: { state: "healthy", item: "healthy", text: "Healthy", others: 0 },
    match: null,
    ...row,
  };
}

const STATION_RANKING = tableRow({ name: "station_ranking" });
const FACT_SALES = tableRow({
  environment: "prod",
  namespace: "gold.sales",
  name: "fact_sales",
  model_kind: "fact",
  owner: { name: "ana.nowak", kind: "USER" },
  row_count: 1204000,
  size_bytes: 98304,
  last_write_at: "2026-11-10T06:00:00Z",
  last_read_at: "2026-11-10T07:50:00Z",
  readers_7d: 2,
  health_summary: { state: "failing", item: "check_failed", text: "Check failed", others: 2 },
});
const DIM_STORE = tableRow({
  environment: "dev",
  name: "dim_store",
  kind: "VIEW",
  model_kind: "dimension",
  owner: { name: "loader", kind: "SERVICE_ACCOUNT" },
  row_count: null,
  size_bytes: null,
  last_write_at: null,
  last_read_at: null,
  readers_7d: 0,
  health_summary: { state: "not_judged", item: "not_judged", text: "Not judged", others: 0 },
});
const LATE_ARRIVAL = tableRow({
  name: "late_arrival",
  health_summary: { state: "warning", item: "late", text: "Late", others: 0 },
});

/**
 * What `GET /api/v1/tables` answers for a query: a search finds a column and a translated description, the
 * text "nothing" finds nothing, the namespace "bronze" holds no table, an environment "staging"
 * does not exist, and the first page has a second one behind its cursor.
 *
 * @param url - The request's URL.
 * @returns The status and the body.
 */
function tablesAnswer(url: URL): { status: number; json: unknown } {
  const query = url.searchParams;
  const page = (items: unknown[], next: string | null): { status: number; json: unknown } => ({
    status: 200,
    json: { items, next_cursor: next, capped: false },
  });
  const q = query.get("q");
  if (query.get("environment") === "staging") {
    return { status: 404, json: { detail: "No environment named staging." } };
  }
  if (query.get("namespace") === "bronze" || q === "nothing") {
    return page([], null);
  }
  if (q !== null) {
    return page(
      [
        {
          ...FACT_SALES,
          match: {
            kind: "column",
            matched: "name",
            column: "store_id",
            column_type: "bigint",
            snippet: null,
            language: null,
            translated: false,
          },
        },
        {
          ...STATION_RANKING,
          match: {
            kind: "table",
            matched: "description",
            column: null,
            column_type: null,
            snippet: `Every ${q} ranked by the trips it served`,
            language: "de",
            translated: true,
          },
        },
      ],
      null,
    );
  }
  if (query.get("cursor") !== null) {
    return page([LATE_ARRIVAL], null);
  }
  return page([STATION_RANKING, FACT_SALES, DIM_STORE], "page-two");
}

/** The path of the table page's table, `prod/gold.sales/fact_sales`. */
export const TABLE_PATH = "/api/v1/environments/prod/namespaces/gold.sales/tables/fact_sales";

/** The path of what the administrator may do with a table. */
const PERMISSIONS_PATH = "/api/v1/principals/admin/permissions";

/** The path of the table's health, which Overview reads without the readers. */
const HEALTH_PATH = `${TABLE_PATH}/health`;

/** The path of the table's references, which the References tab reads. */
const REFERENCES_PATH = `${TABLE_PATH}/references`;

/** What the References tab reads: one reference each way and one hidden each way. */
const REFERENCES = {
  table: "gold.sales.fact_sales",
  outgoing: [
    {
      id: "gold.sales.fact_sales/ref_store_id",
      table: "gold.sales.fact_sales",
      column: "store_id",
      target: "gold.dim_store",
      target_column: "store_id",
      target_exists: true,
      at: null,
    },
  ],
  hidden_outgoing: 1,
  incoming: [
    {
      id: "gold.sales.fact_returns/ref_sale_id",
      table: "gold.sales.fact_returns",
      column: "sale_id",
      target: "gold.sales.fact_sales",
      target_column: "id",
      target_exists: true,
      at: "sold_at",
    },
  ],
  hidden_incoming: 2,
};

/** The path of where the table is defined, which Overview reads for its Defined in fact. */
const DEFINITION_PATH = `${TABLE_PATH}/definition`;

/** The path of the file that defines the table, read only when its dialog opens. */
const DEFINITION_FILE_PATH = `${TABLE_PATH}/definition/file`;

/** Where the table is defined: a file on GitHub, so Defined in has its link. */
const DEFINITION = {
  defined: true,
  repository: "analytics",
  path: "models/gold/fact_sales.sql",
  commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
  line: 1,
  project_version_id: "7f3e2d1c-0b9a-4876-9543-210fedcba987",
  deployed_at: "2026-11-12T05:50:00Z",
  browse_url:
    "https://github.com/acme/analytics/blob/a1b2c3d4e5f60718293a4b5c6d7e8f9012345678/models/gold/fact_sales.sql#L1",
};

/**
 * The file's text: a header, a line wider than a phone, a right-to-left override to mark and
 * markup that must show as text.
 */
const DEFINITION_FILE = {
  ...DEFINITION,
  content: `/* lakana\ngrain: one row per sale\n*/\nSELECT sale_id, store_id, sold_at, amount, customer_email, channel, note FROM silver.sales -- \u202Eevil\n-- <img src=x onerror="window.pwned = 1"> <b>bold</b>\n`,
  bytes: 139,
  reason: null,
  message: null,
};

/** The path of the lineage Overview reads one step each way. */
const LINEAGE_PATH = "/api/v1/environments/prod/graph/lineage";

/** The path the Preview tab queues its preview at. */
const PREVIEW_PATH = `${TABLE_PATH}/preview`;

/** The preview's query run, which is queued at the first poll and has finished at the second. */
const PREVIEW_RUN_PATH = "/api/v1/environments/prod/queries/5b0e7c1a-3d2f-4e6a-9b8c-7d6e5f4a3b2c";

/** The preview's page: a masked column, a long note with a right-to-left override, binary. */
const PREVIEW_PAGE = {
  columns: [
    { name: "sale_id", type: "int64" },
    { name: "customer_email", type: "string" },
    { name: "note", type: "string" },
    { name: "receipt", type: "binary" },
  ],
  columns_cut: 0,
  masked_columns: [{ table: "gold.sales.fact_sales", column: "customer_email" }],
  masked_columns_cut: 0,
  rows: [
    [
      "1",
      "****",
      `Delivered to the back door \u202Eevil ${"and more ".repeat(40)}`,
      { binary: 12 },
    ],
    ["2", "****", null, null],
  ],
  row_cut: [],
  row_count: 2,
  next_offset: null,
  duration_ms: 800,
  preview: { table: "gold.sales.fact_sales" },
};

/** The table's health: a failed check that set the table back, a signal that fired and a pass. */
const HEALTH = {
  days: 7,
  last_maintenance: null,
  last_compaction: {
    run_id: "5b1f0c52-0e0d-4b0a-9b53-6a53b8d2f004",
    finished_at: "2026-11-10T03:12:00Z",
    status: "complete",
    files_before: 214,
    files_after: 2,
    bytes_before: 412_000_000,
    bytes_after: 268_000_000,
    note: "Left as they are, because each takes more memory than a whole new file may: 3 small files.",
  },
  readers: null,
  hidden_checks: 0,
  checks: [
    {
      name: "gold.sales.fact_sales/unique_sale_id",
      check: "unique",
      run_id: "5b1f0c52-0e0d-4b0a-9b53-6a53b8d2f001",
      outcome: "failed",
      on_failure: "fail",
      failing_rows: 12,
      error: null,
      rollback_outcome: "rolled_back",
      kept: false,
      not_published: false,
      finished_at: "2026-11-10T06:05:00Z",
    },
    {
      name: "gold.sales.fact_sales/amount_positive",
      check: "expression",
      run_id: "5b1f0c52-0e0d-4b0a-9b53-6a53b8d2f002",
      outcome: "passed",
      on_failure: "warn",
      failing_rows: null,
      error: null,
      rollback_outcome: null,
      kept: false,
      not_published: false,
      finished_at: "2026-11-10T06:05:00Z",
    },
  ],
  signals: [
    {
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1001",
      signal: "volume",
      column: null,
      state: "fired",
      effect: "warn",
      snapshot_id: "4821",
      observed_at: "2026-11-10T06:06:00Z",
      observed: null,
      band: null,
      alert: null,
      values_hidden: true,
    },
    {
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1002",
      signal: "freshness",
      column: null,
      state: "ok",
      effect: "warn",
      snapshot_id: "4821",
      observed_at: "2026-11-10T06:06:00Z",
      observed: {
        seconds: 3285,
        last_commit_at: "2026-11-10T05:11:15+00:00",
        source: null,
        job: null,
      },
      band: { high: 86400 },
      alert: null,
      values_hidden: false,
      last_fired_at: "2026-11-09T06:06:00Z",
    },
    {
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1003",
      signal: "null_rate",
      column: "avg_temp_c",
      state: "ok",
      effect: "warn",
      snapshot_id: "4821",
      observed_at: "2026-11-10T06:06:00Z",
      observed: { nulls: 0, values: 3, rate: 0 },
      // As learn_band makes it for a column that is never null: median 0, half-width 0.02.
      band: { low: -0.02, high: 0.02, median: 0 },
      alert: null,
      values_hidden: false,
    },
    {
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1004",
      signal: "range",
      column: "measured_at_station_local_time",
      state: "no_history",
      effect: "block",
      snapshot_id: "4821",
      observed_at: "2026-11-10T06:06:00Z",
      observed: { lower: 1762732800000000, upper: 1763121600000000, kind: "timestamp" },
      band: {
        min: 1762128000000000,
        max: 1763121600000000,
        low: 1762041600000000,
        high: 1763208000000000,
      },
      alert: null,
      values_hidden: false,
    },
    {
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1005",
      signal: "drift",
      column: "amount",
      state: "ok",
      effect: "warn",
      snapshot_id: "4821",
      observed_at: "2026-11-10T06:06:00Z",
      observed: { measure: "psi", psi: 0.04, null_rate: 0, kind: "number", median: 42.5 },
      band: {
        threshold: 0.2,
        null_rate: 0,
        kind: "number",
        median: 41.75,
        reference: "previous",
        reference_snapshot_id: "4820",
      },
      alert: null,
      values_hidden: false,
    },
  ],
};

/** Who read the table in the last 7 days, as an administrator's Health tab asks for it. */
const READERS = [
  { principal: "kim.schulz", read_count: 12, last_read_at: "2026-11-10T07:50:00Z" },
  { principal: "loader", read_count: 3, last_read_at: "2026-11-09T21:00:00Z" },
];

/** The table's own node, as its lineage answers start from it. */
const LINEAGE_ROOT = {
  id: "table:9a41c0de-7b62-4f5d-8c3a-1e0f9b7d2a42",
  kind: "table",
  name: "gold.sales.fact_sales",
  distance: 0,
} satisfies GraphNodeOut;

/** What feeds the table, as the server answers it: the asset that builds it, a table that asset reads, its job and its connection. */
const LINEAGE_UP = {
  nodes: [
    LINEAGE_ROOT,
    {
      id: "asset:analytics/gold.sales.fact_sales",
      kind: "asset",
      name: "gold.sales.fact_sales",
      distance: 1,
      repository: "analytics",
    },
    { id: "table:aaaa", kind: "table", name: "staging.stg_sales", distance: 1 },
    { id: "job:analytics/daily_sales", kind: "job", name: "analytics/daily_sales", distance: 1 },
    {
      id: "connection:pg-sales",
      kind: "connection",
      name: "pg-sales",
      distance: 1,
      connection_kind: "postgresql",
    },
  ],
  edges: [
    { kind: "builds", source: "asset:analytics/gold.sales.fact_sales", target: LINEAGE_ROOT.id },
    { kind: "reads", source: "asset:analytics/gold.sales.fact_sales", target: "table:aaaa" },
    {
      kind: "runs",
      source: "job:analytics/daily_sales",
      target: "asset:analytics/gold.sales.fact_sales",
    },
    {
      kind: "uses",
      source: "asset:analytics/gold.sales.fact_sales",
      target: "connection:pg-sales",
    },
  ],
  next_cursor: null,
} satisfies GraphOut;

/** What the table feeds: an asset that reads it and the table that asset builds. */
const LINEAGE_DOWN = {
  nodes: [
    LINEAGE_ROOT,
    {
      id: "asset:analytics/gold.sales.daily_sales",
      kind: "asset",
      name: "gold.sales.daily_sales",
      distance: 1,
      repository: "analytics",
    },
    { id: "table:bbbb", kind: "table", name: "gold.sales.daily_sales", distance: 1 },
  ],
  edges: [
    { kind: "reads", source: "asset:analytics/gold.sales.daily_sales", target: LINEAGE_ROOT.id },
    { kind: "builds", source: "asset:analytics/gold.sales.daily_sales", target: "table:bbbb" },
  ],
  next_cursor: null,
} satisfies GraphOut;

/** The path of what depends on a node, which the Lineage tab's "If this table changes" reads. */
const IMPACT_PATH = "/api/v1/environments/prod/graph/impact";

/**
 * What depends on the table, as the server answers it: the asset that reads it, the table that
 * asset builds, the job that runs it and a check on the table.
 */
const IMPACT = {
  nodes: [
    LINEAGE_ROOT,
    {
      id: "asset:analytics/gold.sales.daily_sales",
      kind: "asset",
      name: "gold.sales.daily_sales",
      distance: 1,
      repository: "analytics",
      reason: "reads gold.sales.fact_sales",
      reason_code: "reads",
      reason_names: "gold.sales.fact_sales",
    },
    {
      id: "table:bbbb",
      kind: "table",
      name: "gold.sales.daily_sales",
      distance: 1,
      reason: "downstream of gold.sales.fact_sales",
      reason_code: "downstream_of",
      reason_names: "gold.sales.fact_sales",
    },
    {
      id: "job:analytics/daily_sales_rollup",
      kind: "job",
      name: "analytics/daily_sales_rollup",
      distance: 1,
      repository: "analytics",
      reason: "runs gold.sales.daily_sales",
      reason_code: "runs",
      reason_names: "gold.sales.daily_sales",
    },
    {
      id: "check:gold.sales.fact_sales/amount_positive",
      kind: "check",
      name: "gold.sales.fact_sales/amount_positive",
      distance: 1,
      reason: "checks gold.sales.fact_sales",
      reason_code: "checks",
      reason_names: "gold.sales.fact_sales",
      table: "gold.sales.fact_sales",
    },
    {
      id: "term:net_revenue",
      kind: "term",
      name: "net_revenue",
      distance: 1,
      reason: "links gold.sales.fact_sales",
      reason_code: "links",
      reason_names: "gold.sales.fact_sales",
    },
  ],
  edges: [
    { kind: "builds", source: "asset:analytics/gold.sales.daily_sales", target: "table:bbbb" },
    {
      kind: "runs",
      source: "job:analytics/daily_sales_rollup",
      target: "asset:analytics/gold.sales.daily_sales",
    },
  ],
  next_cursor: null,
} satisfies GraphOut;

/** The start of a column's impact, which the Columns tab's Used by dialog reads. */
const USED_BY_START = {
  id: `column:${LINEAGE_ROOT.id.slice("table:".length)}/store_id`,
  kind: "column",
  name: "gold.sales.fact_sales.store_id",
  distance: 0,
} satisfies GraphNodeOut;

/**
 * What uses the column `store_id`: the reference it declares to `gold.dim_store`, and a check on
 * the table that may read it.
 */
const USED_BY = {
  nodes: [
    USED_BY_START,
    {
      id: "reference:gold.sales.fact_sales/ref_store_id",
      kind: "reference",
      name: "gold.sales.fact_sales.store_id → gold.dim_store.store_id",
      distance: 1,
      reason: "references gold.sales.fact_sales.store_id",
      reason_code: "references",
      reason_names: "gold.sales.fact_sales.store_id",
      table: "gold.sales.fact_sales",
      column: "store_id",
    },
    {
      id: "check:gold.sales.fact_sales/store_open",
      kind: "check",
      name: "gold.sales.fact_sales/store_open",
      distance: 1,
      reason: "checks gold.sales.fact_sales",
      reason_code: "checks",
      reason_names: "gold.sales.fact_sales",
      may_use: true,
      table: "gold.sales.fact_sales",
    },
  ],
  edges: [],
  next_cursor: null,
} satisfies GraphOut;

/**
 * What an impact question answers: a column's uses for a column, the table's dependants else.
 *
 * @param node - The node asked about.
 * @returns The answer.
 */
function impactAnswer(node: string | null): unknown {
  return node?.startsWith("column:") === true ? USED_BY : IMPACT;
}

/** The path of the table's run lineage, which the Lineage tab reads for "last written". */
const RUN_LINEAGE_PATH = `${TABLE_PATH}/lineage`;

/**
 * When each input last fed the table, one step up: the staging table in a job run, the
 * connection outside one. The staging table's id is the one its lineage node carries.
 */
const RUN_LINEAGE = {
  root_id: LINEAGE_ROOT.id.slice("table:".length),
  nodes: [
    {
      id: LINEAGE_ROOT.id.slice("table:".length),
      name: "gold.sales.fact_sales",
      kind: "TABLE",
      dropped: false,
    },
    { id: "aaaa", name: "staging.stg_sales", kind: "TABLE", dropped: false },
    {
      id: "0c7e5a3b-9d1f-4b2a-8c6e-4f2a0d8b6c1e",
      name: "pg-sales",
      kind: "CONNECTION",
      dropped: false,
      connection_kind: "postgresql",
    },
  ],
  edges: [
    {
      source_id: "aaaa",
      target_id: LINEAGE_ROOT.id.slice("table:".length),
      query_run_id: "7e9a1c3b-5d7f-4b2d-9e1a-3c5e7a9b1d3f",
      run_id: "4b6d8f0a-2c4e-4a6b-8d0f-1a3c5e7b9d2f",
      created_at: "2026-11-10T06:00:00Z",
    },
    {
      source_id: "0c7e5a3b-9d1f-4b2a-8c6e-4f2a0d8b6c1e",
      target_id: LINEAGE_ROOT.id.slice("table:".length),
      query_run_id: null,
      run_id: null,
      created_at: "2026-11-10T05:40:00Z",
    },
  ],
  hidden_nodes: 0,
  truncated: false,
};

/** The path of the graph's join paths, which the References tab's dialog reads. */
const JOIN_PATH_PATH = "/api/v1/environments/prod/graph/join-path";

/**
 * One step of a join path from the fact table.
 *
 * @param to - The table it joins to, its model and its grain.
 * @param to.id - The table's uuid.
 * @param to.name - The table's name.
 * @param to.kind - The table's model kind.
 * @param to.grain - The table's grain.
 * @param columns - The columns on each side.
 * @param direction - The step's direction; `one_to_many` fans out.
 * @param reference - The uuid of the reference it follows.
 * @returns The step.
 */
function joinStep(
  to: { readonly id: string; readonly name: string; readonly kind: string; readonly grain: string },
  columns: readonly [string, string],
  direction: "many_to_one" | "one_to_many",
  reference: string,
): Record<string, unknown> {
  return {
    reference: `reference:${reference}`,
    from_table: LINEAGE_ROOT.id,
    from_name: "gold.sales.fact_sales",
    to_table: `table:${to.id}`,
    to_name: to.name,
    from_columns: [columns[0]],
    to_columns: [columns[1]],
    direction,
    fans_out: direction === "one_to_many",
    from_model_kind: "fact",
    from_grain: "one row per sale",
    to_model_kind: to.kind,
    to_grain: to.grain,
  };
}

/**
 * How the fact table joins to another: to `gold.dim_store` along the reference it declares, to
 * `gold.sales.fact_returns` along the one the returns declare, which fans out; no path to any
 * other table.
 *
 * @param to - The table asked about.
 * @returns The answer.
 */
function joinPathAnswer(to: string | null): unknown {
  const path = (step: Record<string, unknown>): unknown => ({
    paths: [{ steps: [step] }],
    reason: null,
    more_paths: false,
  });
  if (to === "gold.dim_store") {
    return path(
      joinStep(
        {
          id: "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d01",
          name: "gold.dim_store",
          kind: "dimension",
          grain: "one row per store",
        },
        ["store_id", "store_id"],
        "many_to_one",
        "3c2b1a09-8f7e-4d6c-9b5a-4e3d2c1b0a01",
      ),
    );
  }
  if (to === "gold.sales.fact_returns") {
    return path(
      joinStep(
        {
          id: "1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e02",
          name: "gold.sales.fact_returns",
          kind: "fact",
          grain: "one row per return",
        },
        ["sale_id", "sale_id"],
        "one_to_many",
        "4d3c2b1a-9f8e-4e7d-8c6b-5f4e3d2c1b02",
      ),
    );
  }
  return { paths: [], reason: `No reference leads to ${to ?? ""}.`, more_paths: false };
}

/** The path of the environment's check results, which a check's history reads. */
const CHECKS_PATH = "/api/v1/environments/prod/checks";

/** The first part of the id of each day's run in a check's history. */
const RUN_STARTS: Readonly<Record<number, string>> = {
  10: "8a2d4f61",
  9: "5b1f0c52",
  8: "3c9e7a10",
};

/**
 * A check's history, newest first: a failure the day of the table's health, a pass and a run
 * that could not read the table before it.
 *
 * @param check - The check asked about.
 * @returns The answer.
 */
function checksAnswer(check: string | null): unknown {
  const result = (
    day: number,
    outcome: string,
    failing: number | null,
    error: string | null = null,
  ): Record<string, unknown> => ({
    // Each run its own id, so each row names another run.
    run_id: `${RUN_STARTS[day] ?? "5b1f0c52"}-0e0d-4b0a-9b53-6a53b8d2f1${String(day).padStart(2, "0")}`,
    name: check ?? "",
    outcome,
    failing_rows: failing,
    error,
    finished_at: `2026-11-${String(day).padStart(2, "0")}T06:05:00Z`,
    generated: false,
  });
  return {
    items: [
      result(10, "failed", 12),
      result(9, "passed", 0),
      result(8, "errored", null, "The table could not be read."),
    ],
    next_cursor: null,
    hidden: 0,
  };
}

/** The path of the table's signal history, which the Health tab reads. */
const SIGNALS_PATH = `${TABLE_PATH}/health/signals`;

/**
 * The table's signal history, newest first: the volume that fired, a freshness inside its band,
 * and a column's empty values before the signal had history to judge them.
 */
const SIGNAL_HISTORY = {
  items: [
    {
      ...HEALTH.signals[0],
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b2003",
      observed: { added: 120, total: 1204000 },
      band: { low: 900, high: 1100 },
      alert: "Rows written fell to 120, below the usual 900 to 1,100.",
      values_hidden: false,
    },
    {
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b2002",
      signal: "freshness",
      column: null,
      state: "ok",
      effect: "warn",
      snapshot_id: "4820",
      observed_at: "2026-11-09T06:06:00Z",
      observed: {
        seconds: 3240,
        last_commit_at: "2026-11-09T05:12:00+00:00",
        source: null,
        job: null,
      },
      band: { high: 86400 },
      alert: null,
      values_hidden: false,
    },
    {
      ...HEALTH.signals[2],
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b2001",
      column: "customer_email",
      observed: { nulls: 2, values: 1000, rate: 0.002 },
      state: "no_history",
      snapshot_id: "4819",
      observed_at: "2026-11-08T06:06:00Z",
      band: null,
    },
  ],
  next_cursor: null,
};

/** The path of the table's drift profiles, which a drift row's Show profile reads. */
const PROFILES_PATH = `${TABLE_PATH}/profiles`;

/** The table's profiled snapshots, newest first. */
const PROFILES = [
  { snapshot: 4821, at: "2026-11-10T06:06:00Z", rows: 1240, median: 42.5 },
  { snapshot: 4820, at: "2026-11-09T06:06:00Z", rows: 1185, median: 41.75 },
  { snapshot: 4819, at: "2026-11-08T06:06:00Z", rows: 1302, median: 40.25 },
];

/**
 * A profile as the list holds it (without its columns), or with them: `amount`, a number, and
 * `store_id`, a category.
 *
 * @param profile - The snapshot.
 * @param columns - Whether to add the columns.
 * @returns The profile.
 */
function profileAnswer(profile: (typeof PROFILES)[number], columns: boolean): unknown {
  const counts = { rows: profile.rows, nulls: 0, counts_only: false, values_hidden: false };
  return {
    snapshot_id: String(profile.snapshot),
    profiled_at: profile.at,
    rows: profile.rows,
    sampled: null,
    reference: false,
    columns: columns
      ? [
          {
            name: "amount",
            kind: "number",
            ...counts,
            quantiles: Array.from(
              { length: 101 },
              (_, index) => Math.round((profile.median + (index - 50) * 0.75) * 100) / 100,
            ),
            mean: profile.median + 0.5,
            top: null,
            other: null,
            distinct: Math.round(profile.rows * 0.6),
          },
          {
            name: "store_id",
            kind: "category",
            ...counts,
            quantiles: null,
            mean: null,
            top: [
              { value: "st-0042", count: Math.round(profile.rows * 0.4) },
              { value: "st-0017", count: Math.round(profile.rows * 0.35) },
            ],
            other: profile.rows - Math.round(profile.rows * 0.4) - Math.round(profile.rows * 0.35),
            distinct: 3,
          },
        ]
      : null,
  };
}

/**
 * What a lineage question answers.
 *
 * @param direction - `upstream` or `downstream`.
 * @returns The answer.
 */
function lineageAnswer(direction: string | null): unknown {
  return direction === "upstream" ? LINEAGE_UP : LINEAGE_DOWN;
}

/** The subject of a grant, row filter or mask: a person, a service account or a group. */
const KIM = {
  principal_id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c01",
  group_id: null,
  principal: {
    id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c01",
    name: "kim.schulz",
    principal_type: "USER",
  },
  group: null,
};
const ANALYSTS = {
  principal_id: null,
  group_id: "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d01",
  principal: null,
  group: "analysts",
};

/** The grants on the table itself: Kim's Analyst role, and the analysts group's single action. */
const GRANTS = [
  {
    ...KIM,
    id: "6d5c4b3a-2f1e-4d0c-9b8a-7f6e5d4c3b01",
    role: "ANALYST",
    action: null,
    kind: "TABLE",
    environment: "prod",
    namespace: "gold.sales",
    table: "fact_sales",
    granted_by: "0f0e0d0c-0b0a-4909-8807-060504030201",
    granted_at: "2026-10-02T09:00:00Z",
    note: null,
  },
  {
    ...ANALYSTS,
    id: "6d5c4b3a-2f1e-4d0c-9b8a-7f6e5d4c3b02",
    role: null,
    action: "READ_TABLE",
    kind: "TABLE",
    environment: "prod",
    namespace: "gold.sales",
    table: "fact_sales",
    granted_by: "0f0e0d0c-0b0a-4909-8807-060504030201",
    granted_at: "2026-10-03T09:00:00Z",
    note: null,
  },
];

/** What a policy of the table shares. */
const POLICY = {
  environment: "prod",
  namespace: "gold.sales",
  table: "fact_sales",
  created_by: "0f0e0d0c-0b0a-4909-8807-060504030201",
  created_at: "2026-10-03T09:00:00Z",
  bound: true,
};

/** The analysts group sees three stores. */
const ROW_FILTERS = [
  {
    ...POLICY,
    ...ANALYSTS,
    id: "7e6d5c4b-3a2f-4e1d-8c0b-9a8f7e6d5c01",
    expression: "store_id IN (1, 2, 3)",
  },
];

/** Kim sees a hash of the customer's email. */
const COLUMN_MASKS = [
  {
    ...POLICY,
    ...KIM,
    id: "8f7e6d5c-4b3a-4f2e-9d1c-0b9a8f7e6d01",
    column: "customer_email",
    expression: "md5(customer_email)",
  },
];

/** The glossary term `fact_sales` and its `amount` column link to, as the table page names it. */
const NET_REVENUE_REF = { key: "net_revenue", name: "Net revenue" };

/** The table `fact_sales` as its page reads it. */
export const TABLE_DETAIL = {
  name: "fact_sales",
  namespace: "gold.sales",
  uuid: "9a41c0de-7b62-4f5d-8c3a-1e0f9b7d2a42",
  kind: "TABLE",
  metadata_location: "s3://warehouse/gold/sales/fact_sales/metadata/00001.metadata.json",
  schema: ["sale_id", "store_id", "sold_at", "amount"].map((name, index) => ({
    name,
    type: index === 2 ? "timestamp" : "long",
    nullable: index !== 0,
    description: null,
    description_source: null,
    label: null,
    label_source: null,
    label_language: null,
    description_language: null,
    terms: name === "amount" ? [NET_REVENUE_REF] : [],
  })),
  sql: null,
  references: null,
  hidden_references: 0,
  snapshot_id: "4821",
  state: "published",
  state_message: null,
  description: "Every sale in every store, one row per sale.",
  description_source: "project",
  last_write_at: "2026-11-10T06:00:00Z",
  row_count: 1204000,
  size_bytes: 98304,
  file_count: 3,
  expires_at: null,
  expires_soon: false,
  model: {
    kind: "fact",
    grain: "one row per sale",
    key: ["sale_id"],
    key_none: false,
    references: [
      {
        id: "gold.sales.fact_sales/ref_store_id",
        table: "gold.sales.fact_sales",
        column: "store_id",
        target: "gold.dim_store",
        target_column: "store_id",
        target_exists: true,
        at: null,
      },
    ],
    hidden_references: 0,
    measures: [],
    checks: [],
  },
  label: null,
  label_source: null,
  label_language: null,
  description_language: "en",
  language: "en",
  main_language: "en",
  translations: [],
  terms: [NET_REVENUE_REF],
  health: {},
  health_missing: [],
  health_never_judged: {},
  owner: { name: "ana.nowak", kind: "USER" },
  created_at: "2026-10-01T08:00:00Z",
  last_read_at: "2026-11-10T07:50:00Z",
  readers_7d: 2,
  health_summary: { state: "failing", item: "check_failed", text: "Check failed", others: 2 },
  defined_by: null,
  actions: ["drop", "maintain", "set_retention"],
};

/** What the administrator may do with `fact_sales`: everything the page asks about. */
const PERMISSIONS = {
  principal: "admin",
  active: true,
  scope: { kind: "TABLE", environment: "prod", namespace: "gold.sales", table: "fact_sales" },
  items: ["READ_TABLE", "WRITE_TABLE", "DROP_TABLE", "SUBMIT_QUERY"].map((action) => ({
    action,
    allowed: true,
    via: [
      {
        kind: "role",
        grant_id: "6d5c4b3a-2f1e-4d0c-9b8a-7f6e5d4c3b99",
        group: null,
        role: "ADMIN",
        scope: { kind: "INSTANCE", environment: null, namespace: null, table: null },
      },
    ],
    reason: null,
  })),
  next_cursor: null,
  note: null,
};

/** The administrator's profile picture: one pixel, a PNG. */
const PICTURE =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==";

/** Where the Queries screen asks where one may query; none here (`queries.ts` lists some). */
const QUERY_ENVIRONMENTS = "/api/v1/queries/environments";

/** Where the Connections screen asks where one may read connections; none here (`connections.ts` lists some). */
const CONNECTION_ENVIRONMENTS = "/api/v1/connections/environments";

/** The environments the person may read; none here (`jobs.ts` lists two). */
const ENVIRONMENTS = "/api/v1/environments";

/** What the search of `prod` answers by default: every kind searched, nothing found (`search.ts` finds some). */
const SEARCH_KINDS_PATH = "/api/v1/environments/prod/search/kinds";

/** The paths the stubs answer; any other request to the API is a test failure. */
export const STUBBED = [
  "/api/v1/sign-in/session",
  "/api/v1/sign-in/notices",
  "/api/v1/sign-in/oidc",
  "/api/v1/whoami",
  "/api/v1/principals",
  "/api/v1/principals/admin/picture",
  "/api/v1/principals/admin/tokens",
  "/api/v1/settings/sign-in",
  "/api/v1/invites",
  "/api/v1/recovery-links",
  "/api/v1/access/status",
  ...Object.keys(HOME),
  ...Object.keys(CATALOG),
  TABLES,
  TABLE_PATH,
  HEALTH_PATH,
  REFERENCES_PATH,
  LINEAGE_PATH,
  IMPACT_PATH,
  RUN_LINEAGE_PATH,
  JOIN_PATH_PATH,
  CHECKS_PATH,
  SIGNALS_PATH,
  PROFILES_PATH,
  ...PROFILES.map((profile) => `${PROFILES_PATH}/${String(profile.snapshot)}`),
  PERMISSIONS_PATH,
  "/api/v1/grants",
  "/api/v1/row-filters",
  "/api/v1/column-masks",
  DEFINITION_PATH,
  DEFINITION_FILE_PATH,
  PREVIEW_PATH,
  PREVIEW_RUN_PATH,
  `${PREVIEW_RUN_PATH}/result`,
  `${PREVIEW_RUN_PATH}/cancel`,
  QUERY_ENVIRONMENTS,
  CONNECTION_ENVIRONMENTS,
  ENVIRONMENTS,
  SEARCH_KINDS_PATH,
];

/**
 * Answers the session routes as for a signed-in administrator without notices and without an
 * identity provider, Home (with a
 * worker down, an update note and rows in every box), the Catalog (a tree and tables in every
 * health, and the page of `prod/gold.sales/fact_sales`), the administrator's profile picture,
 * Settings' People (under Access, no scope managed by an access file) and Sign-in (the session
 * lengths), no environment to run a
 * query in (`stubQueries` adds two), none to read jobs in (`stubJobs` adds two) and none to
 * read connections in (`stubConnections` adds two).
 *
 * @param page - The page.
 */
export async function signInAsAdmin(page: Page): Promise<void> {
  await page.route("**/api/v1/sign-in/session", (route) => route.fulfill({ json: ADMIN_SESSION }));
  await page.route("**/api/v1/sign-in/notices", (route) => route.fulfill({ json: listPage([]) }));
  // No identity provider: the interface mentions none (`oidc.ts` stubs one).
  await page.route(
    (url) => url.pathname === "/api/v1/sign-in/oidc",
    (route) => route.fulfill({ json: { enabled: false, display_name: null } }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/principals",
    (route) =>
      route.fulfill({
        json: listPage([{ name: "admin", type: "USER", is_active: true, picture: "e1" }]),
      }),
  );
  await page.route("**/api/v1/principals/admin/picture", (route) =>
    route.fulfill({ contentType: "image/png", body: Buffer.from(PICTURE, "base64") }),
  );
  await page.route("**/api/v1/settings/sign-in", (route) =>
    route.fulfill({ json: SIGN_IN_SETTINGS }),
  );
  await page.route("**/api/v1/invites", (route) => route.fulfill({ json: listPage([]) }));
  // The account page's API tokens: none.
  await page.route("**/api/v1/principals/admin/tokens", (route) =>
    route.fulfill({ json: listPage([]) }),
  );
  await page.route("**/api/v1/recovery-links", (route) => route.fulfill({ json: listPage([]) }));
  // People asks whether an access file manages the instance before it offers a new service
  // account: none does (`access.ts` manages some).
  await page.route("**/api/v1/access/status", (route) =>
    route.fulfill({ json: { scopes: [], overrides: [] } }),
  );
  await page.route("**/api/v1/whoami", (route) => route.fulfill({ json: ADMIN_WHOAMI }));
  for (const [path, json] of Object.entries({ ...HOME, ...CATALOG })) {
    await page.route(
      (url) => url.pathname === path,
      (route) => route.fulfill({ json }),
    );
  }
  await page.route(
    (url) => url.pathname === TABLE_PATH,
    (route) => route.fulfill({ json: TABLE_DETAIL }),
  );
  await page.route(
    (url) => url.pathname === HEALTH_PATH,
    (route) =>
      // The Health tab asks for the readers' names as an administrator; Overview does not.
      route.fulfill({
        json:
          new URL(route.request().url()).searchParams.get("readers") === "false"
            ? HEALTH
            : { ...HEALTH, readers: READERS },
      }),
  );
  await page.route(
    (url) => url.pathname === REFERENCES_PATH,
    (route) => route.fulfill({ json: REFERENCES }),
  );
  await page.route(
    (url) => url.pathname === DEFINITION_PATH,
    (route) => route.fulfill({ json: DEFINITION }),
  );
  await page.route(
    (url) => url.pathname === DEFINITION_FILE_PATH,
    (route) => route.fulfill({ json: DEFINITION_FILE }),
  );
  await page.route(
    (url) => url.pathname === LINEAGE_PATH,
    (route) =>
      route.fulfill({
        json: lineageAnswer(new URL(route.request().url()).searchParams.get("direction")),
      }),
  );
  await page.route(
    (url) => url.pathname === IMPACT_PATH,
    (route) =>
      route.fulfill({
        json: impactAnswer(new URL(route.request().url()).searchParams.get("node")),
      }),
  );
  await page.route(
    (url) => url.pathname === RUN_LINEAGE_PATH,
    (route) => route.fulfill({ json: RUN_LINEAGE }),
  );
  await page.route(
    (url) => url.pathname === JOIN_PATH_PATH,
    (route) =>
      route.fulfill({
        json: joinPathAnswer(new URL(route.request().url()).searchParams.get("to")),
      }),
  );
  await page.route(
    (url) => url.pathname === CHECKS_PATH,
    (route) =>
      route.fulfill({
        json: checksAnswer(new URL(route.request().url()).searchParams.get("check")),
      }),
  );
  await page.route(
    (url) => url.pathname === SIGNALS_PATH,
    (route) => route.fulfill({ json: SIGNAL_HISTORY }),
  );
  await page.route(
    (url) => url.pathname === PROFILES_PATH,
    (route) =>
      route.fulfill({
        json: {
          items: PROFILES.map((profile) => profileAnswer(profile, false)),
          next_cursor: null,
        },
      }),
  );
  for (const profile of PROFILES) {
    await page.route(
      (url) => url.pathname === `${PROFILES_PATH}/${String(profile.snapshot)}`,
      (route) => route.fulfill({ json: profileAnswer(profile, true) }),
    );
  }
  await page.route(
    (url) => url.pathname === PERMISSIONS_PATH,
    (route) => route.fulfill({ json: PERMISSIONS }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/grants",
    (route) =>
      // Only the table's own level has grants; the namespaces and the environment have none.
      route.fulfill({
        json: listPage(new URL(route.request().url()).searchParams.has("table") ? GRANTS : []),
      }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/row-filters",
    (route) => route.fulfill({ json: listPage(ROW_FILTERS) }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/column-masks",
    (route) => route.fulfill({ json: listPage(COLUMN_MASKS) }),
  );
  await page.route(
    (url) => url.pathname === PREVIEW_PATH,
    (route) =>
      route.fulfill({ status: 202, json: { query_id: PREVIEW_RUN_PATH.split("/").at(-1) } }),
  );
  let polls = 0;
  await page.route(
    (url) => url.pathname.startsWith(PREVIEW_RUN_PATH),
    (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/result")) {
        return route.fulfill({ json: PREVIEW_PAGE });
      }
      const status = path.endsWith("/cancel") || polls++ > 0 ? "SUCCEEDED" : "QUEUED";
      return route.fulfill({
        json: { query_id: PREVIEW_RUN_PATH.split("/").at(-1), status },
      });
    },
  );
  await page.route(
    (url) => url.pathname === TABLES,
    (route) => route.fulfill(tablesAnswer(new URL(route.request().url()))),
  );
  await page.route(
    (url) => url.pathname === QUERY_ENVIRONMENTS,
    (route) => route.fulfill({ json: listPage([]) }),
  );
  await page.route(
    (url) => url.pathname === CONNECTION_ENVIRONMENTS,
    (route) => route.fulfill({ json: listPage([]) }),
  );
  await page.route(
    (url) => url.pathname === ENVIRONMENTS,
    (route) => route.fulfill({ json: listPage([]) }),
  );
  await page.route(
    (url) => url.pathname === SEARCH_KINDS_PATH,
    (route) =>
      route.fulfill({
        json: {
          items: ["table", "column", "run", "principal", "term"].map((kind) => ({
            kind,
            searched: true,
            count: 0,
            capped: false,
            results: [],
          })),
        },
      }),
  );
}

/**
 * Answers the session with a passkey touch from a moment ago, on top of `signInAsAdmin`: a write
 * that `guarded` sends (a drop, a namespace's deletion, a connection's save) goes at once, as for
 * a person who just confirmed. A check of the touch itself stubs a stale one, or a 403.
 *
 * @param page - The page.
 */
export async function freshTouch(page: Page): Promise<void> {
  await page.route("**/api/v1/sign-in/session", (route) =>
    route.fulfill({
      json: { ...ADMIN_SESSION, step_up_until: new Date(stubNow() + 3_600_000).toISOString() },
    }),
  );
}

/**
 * Runs axe over the page with the WCAG 2.2 AA tags.
 *
 * @param page - The page to check.
 * @returns The violations' ids and targets.
 */
export async function violations(page: Page): Promise<string[]> {
  const results = await runAxe(page);
  return results.violations.map(
    (violation) =>
      `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`,
  );
}

/**
 * How far a measured length may miss a whole pixel and still count as it, in CSS pixels.
 *
 * Firefox and WebKit can report a length a little off the one asked for, where Chromium gives
 * the exact number: Firefox a 24 px gap as 23.99998 and a 20 px height as 20.00002, WebKit a
 * drawing 1319.7765 px wide as 1319.7656, as it cuts a length down to its layout unit of 1/64 px
 * (0.0156). The tolerance is a little above that unit. A real layout fault is off by a pixel or
 * more, so it hides none.
 */
export const SUB_PIXEL = 0.02;

/** The hosts the suite's preview server answers on (playwright.config.ts). */
const OWN_HOST = String.raw`(?:127\.0\.0\.1|localhost):4173/`;

/**
 * WebKit's error for a fetch of the page's own origin that failed: "Fetch API cannot load … due to
 * access control checks" (a same-origin request has none to fail).
 *
 * WebKit uses this wording for any failed same-origin fetch, not only for one a navigation
 * cancelled, so the wording alone could hide a real API failure. `consoleErrors` therefore leaves
 * it out only while the page is navigating: from the main frame's navigation request until the
 * new document's DOMContentLoaded. That is when a navigation cuts off the old document's fetches,
 * and the rejection reaches the old document as an uncaught error (a `pageerror`): the interface's
 * request code does not catch it. A fetch that fails at any other time still counts, as does every
 * such failure in Chromium ("Failed to fetch").
 */
const WEBKIT_FETCH_FAILED = new RegExp(
  String.raw`^Fetch API cannot load http://${OWN_HOST}\S* due to access control checks\.$`,
);

/**
 * Firefox's error for a font download a navigation cancelled: status 2152398850 (0x804B0002,
 * NS_BINDING_ABORTED), for one of the page's own fonts. It can arrive as a console message or as
 * a page error ("[JavaScript Error: \"downloadable font: …\"]"), so both are checked. A missing
 * font (404) or any other status still counts.
 */
const FIREFOX_FONT_ABORTED = new RegExp(
  String.raw`downloadable font: download failed \(.*\): status=2152398850 source: http://${OWN_HOST}assets/`,
);

/**
 * Collects the console errors and page errors of a page, without the two errors of a load a
 * navigation cut off (`WEBKIT_FETCH_FAILED`, `FIREFOX_FONT_ABORTED`).
 *
 * @param page - The page to listen to.
 * @returns The list, filled as errors arrive.
 */
export function consoleErrors(page: Page): string[] {
  const errors: string[] = [];
  let navigating = false;
  page.on("request", (request) => {
    if (request.isNavigationRequest() && request.frame() === page.mainFrame()) {
      navigating = true;
    }
  });
  page.on("domcontentloaded", () => {
    navigating = false;
  });
  page.on("console", (message) => {
    const text = message.text();
    if (message.type() === "error" && !FIREFOX_FONT_ABORTED.test(text)) {
      errors.push(text);
    }
  });
  // Playwright splits WebKit's message at its first colon ("Fetch API cannot load http" as the
  // name, "/localhost:4173/… due to access control checks." as the message); the stack's first
  // line holds it whole.
  page.on("pageerror", (error) => {
    const aborted =
      FIREFOX_FONT_ABORTED.test(error.message) ||
      (navigating && WEBKIT_FETCH_FAILED.test(error.stack?.split("\n")[0] ?? ""));
    if (!aborted) {
      errors.push(error.message);
    }
  });
  return errors;
}

/**
 * On the References tab, opens How does this join to… and asks for the path to a table: once its
 * suggestions have arrived, Escape closes them, and Show the path sends the name typed.
 *
 * @param page - The page, on the References tab.
 * @param to - The dotted table to ask for.
 * @returns The dialog, once the answer shows.
 */
export async function askJoinPath(page: Page, to: string): Promise<Locator> {
  await page.getByRole("button", { name: "How does this join to…" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("combobox", { name: "Table" }).fill(to);
  await expect(page.getByRole("option").first()).toBeAttached();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("listbox")).toHaveCount(0);
  await dialog.getByRole("button", { name: "Show the path" }).click();
  await expect(dialog.locator(".join-answer").getByRole("list").first()).toBeVisible();
  return dialog;
}

/**
 * Moves the focus with Tab until it reaches the element; in Firefox, with Shift+Tab when Tab does
 * not.
 *
 * Tab past the last element wraps to the first in Chromium and WebKit, so going forwards reaches
 * every element. Firefox wraps to `<body>`, and its next Tab need not start at the top: the
 * diagnosis of 0.23.0 saw it go on at the main area's first field, so the elements before that
 * were never reached forwards. Going backwards from there reaches them. Only Firefox goes back:
 * in Chromium and WebKit a component that swallows Tab (a keyboard trap) still fails here.
 *
 * @param page - The page.
 * @param target - The element.
 */
export async function tabTo(page: Page, target: Locator): Promise<void> {
  const firefox = page.context().browser()?.browserType().name() === "firefox";
  // Enough to come round the page once: Settings lists sixteen places beside the sidebar.
  for (const key of firefox ? ["Tab", "Shift+Tab"] : ["Tab"]) {
    for (let step = 0; step < 60; step += 1) {
      if (await target.evaluate((node) => node === document.activeElement)) {
        return;
      }
      await page.keyboard.press(key);
    }
  }
  throw new Error(
    firefox ? "Neither Tab nor Shift+Tab reached the element" : "Tab never reached the element",
  );
}
