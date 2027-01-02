/**
 * What the server answers the table page with, for tests: `prod/gold.sales/fact_sales`, a fact
 * table owned by Ana, and a builder for variations of it.
 *
 * @packageDocumentation
 */
import type {
  ColumnMaskOut,
  ColumnOut,
  GrantOut,
  GraphNodeOut,
  GraphOut,
  PermissionsOut,
  QueryRunStatus,
  QueryStatusOut,
  ResultPageOut,
  RowFilterOut,
  TableDefinitionFileOut,
  TableDefinitionOut,
  TableHealthOut,
  TableOut,
} from "../api";
import type { JoinPathsOut, JoinStepOut } from "../api/graph";
import type {
  CheckResultOut,
  CheckResultPageOut,
  HealthSignalPageOut,
  RunLineageOut,
} from "../api/history";
import type { ColumnProfileOut, TableProfileOut, TableProfilePageOut } from "../api/profiles";
import type { FakeRoute } from "./server";

/**
 * One column.
 *
 * @param name - The column's name.
 * @param type - Its Iceberg type.
 * @param overrides - The fields that differ.
 * @returns The column.
 */
function column(name: string, type: string, overrides: Partial<ColumnOut> = {}): ColumnOut {
  return {
    name,
    type,
    nullable: true,
    description: null,
    description_source: null,
    label: null,
    label_source: null,
    label_language: null,
    description_language: null,
    terms: [],
    ...overrides,
  };
}

/** A fact table in prod.gold.sales: a key, a reference, a measure and a column with personal data. */
export const TABLE: TableOut = {
  name: "fact_sales",
  namespace: "gold.sales",
  uuid: "9a41c0de-7b62-4f5d-8c3a-1e0f9b7d2a42",
  kind: "TABLE",
  metadata_location: "s3://warehouse/gold/sales/fact_sales/metadata/00001.metadata.json",
  schema: [
    column("sale_id", "long", { nullable: false }),
    column("store_id", "long"),
    column("sold_at", "timestamp"),
    column("amount", "decimal(10,2)"),
    column("customer_email", "string"),
    column("channel", "string"),
    column("note", "string"),
  ],
  defined_by: null,
  actions: ["drop", "maintain", "set_retention"],
  sql: null,
  references: null,
  hidden_references: 0,
  snapshot_id: "4821",
  state: "published",
  state_message: null,
  description: "Every sale in every store, one row per sale.",
  description_source: "project",
  last_write_at: "2026-11-12T06:00:00Z",
  row_count: 1_204_000,
  size_bytes: 3_100_000,
  file_count: 12,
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
    measures: [
      {
        id: "gold.sales.fact_sales/measure_amount",
        column: "amount",
        aggregation: "sum",
        additivity: "additive",
        not_over: [],
        unit: null,
        currency: "EUR",
        label: null,
        description: null,
      },
    ],
    checks: [],
  },
  label: null,
  label_source: null,
  label_language: null,
  description_language: "en",
  language: "en",
  main_language: "en",
  translations: [],
  terms: [],
  health: {},
  health_missing: [],
  health_never_judged: {},
  owner: { name: "ana.nowak", kind: "USER" },
  created_at: "2026-10-01T08:00:00Z",
  last_read_at: "2026-11-13T07:30:00Z",
  readers_7d: 3,
  health_summary: { state: "healthy", item: "healthy", text: "Healthy", others: 0 },
};

/**
 * The fact table with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The table.
 */
export function table(overrides: Partial<TableOut> = {}): TableOut {
  return { ...TABLE, ...overrides };
}

/**
 * What a person may do on a table.
 *
 * @param person - The person's principal name.
 * @param allowed - The actions the person may do; every other one is refused.
 * @returns The answer.
 */
export function permissions(person: string, allowed: readonly string[]): PermissionsOut {
  const actions = ["READ_TABLE", "WRITE_TABLE", "DROP_TABLE", "SUBMIT_QUERY"];
  return {
    principal: person,
    active: true,
    scope: { kind: "TABLE", environment: "prod", namespace: "gold.sales", table: "fact_sales" },
    items: actions.map((action) => ({
      action,
      allowed: allowed.includes(action),
      via: [],
      reason: allowed.includes(action) ? null : "No grant gives it.",
    })),
    note: null,
  };
}

/** The path of the fact table on the server. */
export const TABLE_PATH = "/api/v1/environments/prod/namespaces/gold.sales/tables/fact_sales";

/** The newest result of one check, as the server answers it; the type is not exported. */
type CheckResult = TableHealthOut["checks"][number];

/** One health signal, as the server answers it; the type is not exported. */
type SignalResult = TableHealthOut["signals"][number];

/**
 * The name of the fact table's `unique_sale_id` check as the server sends it,
 * `<namespace>.<table>/<check>`; the history tests read it.
 */
export const HISTORY_CHECK = "gold.sales.fact_sales/unique_sale_id";

/**
 * A check that passed, with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The check's newest result.
 */
export function checkResult(overrides: Partial<CheckResult> = {}): CheckResult {
  return {
    name: HISTORY_CHECK,
    check: "unique",
    run_id: "5b1f0c52-0e0d-4b0a-9b53-6a53b8d2f001",
    outcome: "passed",
    on_failure: "fail",
    failing_rows: null,
    error: null,
    rollback_outcome: null,
    kept: false,
    not_published: false,
    finished_at: "2026-11-12T06:05:00Z",
    ...overrides,
  };
}

/**
 * A signal that did not fire, with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The signal's current state.
 */
export function signalResult(overrides: Partial<SignalResult> = {}): SignalResult {
  return {
    id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1001",
    signal: "volume",
    column: null,
    state: "ok",
    effect: "warn",
    snapshot_id: "4821",
    observed_at: "2026-11-12T06:06:00Z",
    observed: null,
    band: null,
    alert: null,
    values_hidden: false,
    ...overrides,
  };
}

/**
 * The drift signal of the fact table's `amount`: it fired on snapshot 4823, judged against the
 * profile of the snapshot before it, 4822.
 */
export const DRIFT_SIGNAL: SignalResult = signalResult({
  id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b1021",
  signal: "drift",
  column: "amount",
  state: "fired",
  snapshot_id: "4823",
  observed: { measure: "psi", psi: 0.3127, null_rate: 0, kind: "number", median: 42.1 },
  band: {
    threshold: 0.2,
    null_rate: 0,
    kind: "number",
    median: 18.5,
    reference: "previous",
    reference_snapshot_id: "4822",
  },
  alert: "gold.sales.fact_sales: drift of amount: median 42.10, usually 18.50",
});

/** The path of the fact table's profiles on the server. */
export const PROFILES_PATH = `${TABLE_PATH}/profiles`;

/**
 * The profile of the fact table's `amount` in one snapshot: a number whose median is `median`.
 *
 * @param median - Its median; the other deciles stand 10 apart around it.
 * @param overrides - The fields that differ.
 * @returns The column's profile.
 */
function amountProfile(
  median: number,
  overrides: Partial<ColumnProfileOut> = {},
): ColumnProfileOut {
  return {
    name: "amount",
    kind: "number",
    rows: 1200,
    nulls: 0,
    counts_only: false,
    quantiles: Array.from({ length: 101 }, (_, index) => median + index - 50),
    mean: median,
    top: null,
    other: null,
    distinct: 840,
    values_hidden: false,
    ...overrides,
  };
}

/**
 * One profile of the fact table, without its columns, as the list holds it.
 *
 * @param snapshot - Its snapshot.
 * @param overrides - The fields that differ.
 * @returns The profile.
 */
export function listedProfile(
  snapshot: string | null,
  overrides: Partial<TableProfileOut> = {},
): TableProfileOut {
  return {
    snapshot_id: snapshot,
    profiled_at: "2026-11-12T06:06:00Z",
    rows: 1200,
    sampled: null,
    reference: false,
    columns: null,
    ...overrides,
  };
}

/**
 * One profile of the fact table with its columns: `amount` and `country`.
 *
 * @param snapshot - Its snapshot.
 * @param median - The median of `amount`.
 * @param overrides - The fields that differ.
 * @returns The profile.
 */
export function tableProfile(
  snapshot: string,
  median: number,
  overrides: Partial<TableProfileOut> = {},
): TableProfileOut {
  return listedProfile(snapshot, {
    columns: [
      amountProfile(median),
      {
        ...amountProfile(0),
        name: "country",
        kind: "category",
        quantiles: null,
        mean: null,
        top: [{ value: "SE", count: 1200 }],
        other: 0,
        distinct: 1,
      },
    ],
    ...overrides,
  });
}

/** The fact table's profiles, newest first: 4823 (judged), 4822 (its reference) and 4821. */
export const PROFILE_LIST: TableProfilePageOut = {
  items: [
    listedProfile("4823"),
    listedProfile("4822", { profiled_at: "2026-11-11T06:06:00Z", rows: 1100 }),
    listedProfile("4821", { profiled_at: "2026-11-10T06:06:00Z", rows: 980, sampled: 500 }),
  ],
  next_cursor: null,
};

/** A healthy table's health: one check that passed and one signal that is within its band. */
export const HEALTH: TableHealthOut = {
  days: 7,
  last_maintenance: null,
  last_compaction: null,
  checks: [checkResult()],
  readers: null,
  hidden_checks: 0,
  signals: [signalResult()],
};

/** Who read the fact table in the last seven days, as an administrator is told. */
export const READERS: NonNullable<TableHealthOut["readers"]> = [
  { principal: "kim.schulz", read_count: 4, last_read_at: "2026-11-13T07:30:00Z" },
  { principal: "ana.nowak", read_count: 1, last_read_at: "2026-11-11T16:00:00Z" },
];

/** The last compaction of the fact table: many small files became a few. */
export const COMPACTION: NonNullable<TableHealthOut["last_compaction"]> = {
  run_id: "5d4c3b2a-1908-4f7e-8d6c-5b4a39281706",
  finished_at: "2026-11-12T03:00:00Z",
  status: "complete",
  files_before: 1_200,
  files_after: 3,
  bytes_before: 96_400_000,
  bytes_after: 48_200_000,
  note: null,
};

/** The last maintenance of the fact table: it expired snapshots and deleted orphaned files. */
export const MAINTENANCE: NonNullable<TableHealthOut["last_maintenance"]> = {
  run_id: "3c2b1a09-8f7e-4d6c-9b5a-4e3d2c1b0a99",
  finished_at: "2026-11-12T02:00:00Z",
  status: "complete",
  snapshots_expired: 14,
  files_deleted: 37,
  bytes_deleted: 48_200_000,
  tags_removed: 1,
};

/**
 * The health with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The health.
 */
export function health(overrides: Partial<TableHealthOut> = {}): TableHealthOut {
  return { ...HEALTH, ...overrides };
}

/** The path of the environment's check results on the server. */
export const CHECKS_PATH = "/api/v1/environments/prod/checks";

/**
 * One result of the fact table's `unique_sale_id` check, as the history lists it, with some
 * fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The result.
 */
export function historyResult(overrides: Partial<CheckResultOut> = {}): CheckResultOut {
  return {
    run_id: "5b1f0c52-0e0d-4b0a-9b53-6a53b8d2f001",
    name: HISTORY_CHECK,
    outcome: "passed",
    failing_rows: 0,
    error: null,
    finished_at: "2026-11-12T06:05:00Z",
    generated: false,
    ...overrides,
  };
}

/** The check's history: three results, newest first, on one page. */
export const CHECK_HISTORY: CheckResultPageOut = {
  items: [
    historyResult(),
    historyResult({
      run_id: "6c2a1d63-1f1e-4c1b-8c64-7b64c9e3f002",
      outcome: "failed",
      failing_rows: 12,
      finished_at: "2026-11-11T06:05:00Z",
    }),
    historyResult({
      run_id: "7d3b2e74-2a2f-4d2c-9d75-8c75dae4f003",
      outcome: "errored",
      failing_rows: null,
      error: "The table could not be read.",
      finished_at: "2026-11-10T06:05:00Z",
    }),
  ],
  next_cursor: null,
  hidden: 0,
};

/** The path of the fact table's signal history on the server. */
export const SIGNALS_PATH = `${TABLE_PATH}/health/signals`;

/**
 * One observation of the fact table's signal history, as the server lists it (with no
 * `last_fired_at`, which only the current state carries), with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The observation.
 */
export function historySignal(overrides: Partial<SignalResult> = {}): SignalResult {
  const observation: { -readonly [K in keyof SignalResult]?: SignalResult[K] } =
    signalResult(overrides);
  delete observation.last_fired_at;
  return observation as SignalResult;
}

/**
 * The fact table's signal history: three observations, newest first, on one page: a volume that
 * fired and blocked publication, a freshness within its band, and a column's empty values not
 * judged yet.
 */
export const SIGNAL_HISTORY: HealthSignalPageOut = {
  items: [
    historySignal({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b2003",
      state: "fired",
      effect: "block",
      snapshot_id: "4823",
      observed_at: "2026-11-13T06:06:00Z",
      observed: { added: 120, total: 48_120 },
      band: { low: 900, high: 1100 },
      alert: "Rows written fell to 120, below the usual 900 to 1,100.",
    }),
    historySignal({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b2002",
      signal: "freshness",
      snapshot_id: "4822",
      observed_at: "2026-11-12T06:06:00Z",
      observed: { seconds: 3240 },
      band: { high: 86_400 },
    }),
    historySignal({
      id: "0c7d7f0e-5c10-4b64-a3f0-5a0b9f6b2001",
      signal: "null_rate",
      column: "customer_email",
      state: "no_history",
      snapshot_id: "4821",
      observed_at: "2026-11-10T06:06:00Z",
      observed: { nulls: 2, values: 1000 },
    }),
  ],
  next_cursor: null,
};

/** An edge of a lineage answer. */
type GraphEdge = GraphOut["edges"][number];

/**
 * A node of the lineage, with its id built as the server builds it from the kind and the name.
 *
 * @param kind - The node kind: table, asset, job or connection.
 * @param name - Its name; a dotted name for a table and an asset, `<repository>/<job>` for a job.
 * @param distance - Assets crossed from the table; a job or connection has its asset's.
 * @param overrides - The fields that differ, such as an asset's `id` and `repository`.
 * @returns The node.
 */
export function graphNode(
  kind: GraphNodeOut["kind"],
  name: string,
  distance: number,
  overrides: Partial<GraphNodeOut> = {},
): GraphNodeOut {
  return { id: `${kind}:${name}`, kind, name, distance, ...overrides };
}

/**
 * An asset of the lineage: its id names its repository, its name is the table it builds.
 *
 * @param name - The dotted table it builds.
 * @param distance - Assets crossed from the table, itself included.
 * @param repository - The repository that declares it.
 * @returns The node.
 */
export function assetNode(name: string, distance: number, repository = "analytics"): GraphNodeOut {
  return graphNode("asset", name, distance, { id: `asset:${repository}/${name}`, repository });
}

/**
 * An edge of the lineage, as the server writes it: `builds` and `reads` from an asset to a table,
 * `runs` from a job to an asset, `uses` from an asset to a connection.
 *
 * @param kind - The edge's kind.
 * @param source - The node it leaves.
 * @param target - The node it reaches.
 * @returns The edge.
 */
export function graphEdge(
  kind: GraphEdge["kind"],
  source: GraphNodeOut,
  target: GraphNodeOut,
): GraphEdge {
  return { kind, source: source.id, target: target.id };
}

/** The table's own node: its id is built from the table's uuid. */
export const ROOT: GraphNodeOut = {
  id: `table:${TABLE.uuid}`,
  kind: "table",
  name: "gold.sales.fact_sales",
  distance: 0,
};

/**
 * A lineage answer: the table's own node, then the others.
 *
 * @param others - The other nodes.
 * @param edges - The edges between them.
 * @returns The answer.
 */
export function lineage(
  others: readonly GraphNodeOut[],
  edges: readonly GraphEdge[] = [],
): GraphOut {
  return { nodes: [ROOT, ...others], edges, next_cursor: null };
}

/** The asset that builds the fact table. */
const FACT_ASSET = assetNode("gold.sales.fact_sales", 1);

/** The staging table the fact table's asset reads. */
const STG_SALES = graphNode("table", "staging.stg_sales", 1);

/** The job that runs the fact table's asset; a job's name starts with its repository. */
const DAILY_SALES_JOB = graphNode("job", "analytics/daily_sales", 1, { repository: "analytics" });

/** The connection the fact table's asset loads from. */
const PG_SALES = graphNode("connection", "pg-sales", 1, { connection_kind: "postgresql" });

/**
 * What feeds the fact table, one step up, as the server answers it: the asset that builds it,
 * the staging table that asset reads, the job that runs it and the connection it uses. The job
 * and the connection are leaves at their asset's distance.
 */
export const UP: GraphOut = lineage(
  [FACT_ASSET, STG_SALES, DAILY_SALES_JOB, PG_SALES],
  [
    graphEdge("builds", FACT_ASSET, ROOT),
    graphEdge("reads", FACT_ASSET, STG_SALES),
    graphEdge("runs", DAILY_SALES_JOB, FACT_ASSET),
    graphEdge("uses", FACT_ASSET, PG_SALES),
  ],
);

/** The job run whose task last wrote the fact table from the staging table. */
export const WRITING_RUN = "4b6d8f0a-2c4e-4a6b-8d0f-1a3c5e7b9d2f";

/** When the staging table last fed the fact table. */
export const STG_WRITTEN_AT = "2026-11-30T06:00:00Z";

/** When the connection last fed the fact table. */
export const PG_WRITTEN_AT = "2026-11-30T05:00:00Z";

/**
 * The fact table's run lineage one step up (`GET …/lineage`): the staging table fed it in a job
 * run, the connection outside one. The staging table's id is the dotted name the graph fixture
 * gives its node (`table:staging.stg_sales`); the server sends the table's uuid in both.
 */
export const RUN_LINEAGE: RunLineageOut = {
  root_id: TABLE.uuid,
  nodes: [
    { id: TABLE.uuid, name: "gold.sales.fact_sales", kind: "TABLE", dropped: false },
    { id: "staging.stg_sales", name: "staging.stg_sales", kind: "TABLE", dropped: false },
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
      source_id: "staging.stg_sales",
      target_id: TABLE.uuid,
      query_run_id: "7e9a1c3b-5d7f-4b2d-9e1a-3c5e7a9b1d3f",
      run_id: WRITING_RUN,
      created_at: STG_WRITTEN_AT,
    },
    {
      source_id: "0c7e5a3b-9d1f-4b2a-8c6e-4f2a0d8b6c1e",
      target_id: TABLE.uuid,
      query_run_id: null,
      run_id: null,
      created_at: PG_WRITTEN_AT,
    },
  ],
  hidden_nodes: 0,
  truncated: false,
};

/** The asset that builds the staging table, two steps up. */
const STG_ASSET = assetNode("staging.stg_sales", 2);

/** The raw table the staging table's asset reads, two steps up. */
const SALES_RAW = graphNode("table", "bronze.sales_raw", 2);

/** What feeds the fact table two steps up: {@link UP}, and the staging table's asset and its source. */
export const UP2: GraphOut = lineage(
  [...UP.nodes.slice(1), STG_ASSET, SALES_RAW],
  [
    ...UP.edges,
    graphEdge("builds", STG_ASSET, STG_SALES),
    graphEdge("reads", STG_ASSET, SALES_RAW),
  ],
);

/** The asset that builds the daily table from the fact table. */
const DAILY_ASSET = assetNode("gold.sales.daily_sales", 1);

/** The table the fact table feeds. */
const DAILY_SALES = graphNode("table", "gold.sales.daily_sales", 1);

/** What the fact table feeds, one step down: the asset that reads it and the table it builds. */
export const DOWN: GraphOut = lineage(
  [DAILY_ASSET, DAILY_SALES],
  [graphEdge("reads", DAILY_ASSET, ROOT), graphEdge("builds", DAILY_ASSET, DAILY_SALES)],
);

/** The path of the graph's impact route. */
export const IMPACT_PATH = "/api/v1/environments/prod/graph/impact";

/**
 * A node of an impact answer: a node of the graph with the reason the server gives for it.
 *
 * @param node - The node.
 * @param code - The reason's code.
 * @param names - The name the reason names.
 * @param overrides - The fields that differ, such as `table` or `may_use`.
 * @returns The node.
 */
export function impactNode(
  node: GraphNodeOut,
  code: NonNullable<GraphNodeOut["reason_code"]>,
  names: string,
  overrides: Partial<GraphNodeOut> = {},
): GraphNodeOut {
  return {
    ...node,
    reason: `${code.replaceAll("_", " ")} ${names}`,
    reason_code: code,
    reason_names: names,
    may_use: false,
    ...overrides,
  };
}

/** The asset that builds the daily table from the fact table, as impact lists it. */
const IMPACT_ASSET = impactNode(DAILY_ASSET, "reads", "gold.sales.fact_sales");

/** The table the fact table feeds, as impact lists it. */
const IMPACT_DAILY = impactNode(DAILY_SALES, "downstream_of", "gold.sales.fact_sales");

/** The job that runs the daily table's asset, as impact lists it. */
const IMPACT_JOB = impactNode(
  graphNode("job", "analytics/daily_sales_rollup", 1, { repository: "analytics" }),
  "runs",
  "gold.sales.daily_sales",
);

/**
 * What changes when the fact table changes (`GET …/graph/impact`): the table itself, one of its
 * columns, the asset that reads it and the table that asset builds, the job that runs it, a check
 * and a row filter on the table, and a glossary term that links it.
 */
export const IMPACT: GraphOut = {
  nodes: [
    ROOT,
    impactNode(
      graphNode("column", "gold.sales.fact_sales.sale_id", 1),
      "column_of",
      "gold.sales.fact_sales",
    ),
    IMPACT_ASSET,
    IMPACT_DAILY,
    IMPACT_JOB,
    impactNode(
      graphNode("check", "gold.sales.fact_sales/amount_positive", 1),
      "checks",
      "gold.sales.fact_sales",
      { table: "gold.sales.fact_sales" },
    ),
    impactNode(
      graphNode("row_filter", "row filter on gold.sales.fact_sales", 1, {
        id: "row_filter:9f1c2b3a-4d5e-4f60-8a7b-1c2d3e4f5a6b",
      }),
      "filters",
      "gold.sales.fact_sales",
      { table: "gold.sales.fact_sales" },
    ),
    impactNode(graphNode("term", "revenue", 1), "links", "gold.sales.fact_sales"),
  ],
  edges: [
    graphEdge("reads", IMPACT_ASSET, ROOT),
    graphEdge("builds", IMPACT_ASSET, IMPACT_DAILY),
    graphEdge("runs", IMPACT_JOB, IMPACT_ASSET),
  ],
  next_cursor: null,
};

/**
 * A grant on the fact table, with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The grant.
 */
export function grant(overrides: Partial<GrantOut> = {}): GrantOut {
  return {
    id: "6d5c4b3a-2f1e-4d0c-9b8a-7f6e5d4c3b01",
    principal_id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c01",
    group_id: null,
    principal: {
      id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c01",
      name: "kim.schulz",
      principal_type: "USER",
    },
    group: null,
    role: "ANALYST",
    action: null,
    kind: "TABLE",
    environment: "prod",
    namespace: "gold.sales",
    table: "fact_sales",
    granted_by: "0f0e0d0c-0b0a-4909-8807-060504030201",
    granted_at: "2026-10-02T09:00:00Z",
    note: null,
    ...overrides,
  };
}

/**
 * The grants on the fact table: Kim's Analyst role, the loader service account's single action,
 * the analysts group's Viewer role, and one whose person was deleted while the list was read.
 */
export const GRANTS: readonly GrantOut[] = [
  grant(),
  grant({
    id: "6d5c4b3a-2f1e-4d0c-9b8a-7f6e5d4c3b02",
    principal_id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c02",
    principal: {
      id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c02",
      name: "loader",
      principal_type: "SERVICE_ACCOUNT",
    },
    role: null,
    action: "WRITE_TABLE",
  }),
  grant({
    id: "6d5c4b3a-2f1e-4d0c-9b8a-7f6e5d4c3b03",
    principal_id: null,
    group_id: "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d01",
    principal: null,
    group: "analysts",
    role: "VIEWER",
  }),
  grant({
    id: "6d5c4b3a-2f1e-4d0c-9b8a-7f6e5d4c3b04",
    principal_id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c09",
    principal: null,
    role: "VIEWER",
  }),
];

/** The path of the grants listing on the server. */
export const GRANTS_PATH = "/api/v1/grants";

/**
 * A row filter on the fact table, with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The row filter.
 */
export function rowFilter(overrides: Partial<RowFilterOut> = {}): RowFilterOut {
  return {
    id: "7e6d5c4b-3a2f-4e1d-8c0b-9a8f7e6d5c01",
    principal_id: null,
    group_id: "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d01",
    principal: null,
    group: "analysts",
    environment: "prod",
    namespace: "gold.sales",
    table: "fact_sales",
    expression: "store_id IN (1, 2, 3)",
    created_by: "0f0e0d0c-0b0a-4909-8807-060504030201",
    created_at: "2026-10-03T09:00:00Z",
    bound: true,
    ...overrides,
  };
}

/** The fact table's row filters: the analysts group sees three stores. */
export const FILTERS: readonly RowFilterOut[] = [rowFilter()];

/** The fact table's column masks: Kim sees a hash of the customer's email. */
export const MASKS: readonly ColumnMaskOut[] = [
  {
    ...rowFilter({
      id: "8f7e6d5c-4b3a-4f2e-9d1c-0b9a8f7e6d01",
      principal_id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c01",
      group_id: null,
      principal: {
        id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c01",
        name: "kim.schulz",
        principal_type: "USER",
      },
      group: null,
      expression: "sha256(customer_email)",
    }),
    column: "customer_email",
  },
];

/** The path of the graph's join-path route. */
export const JOIN_PATH_PATH = "/api/v1/environments/prod/graph/join-path";

/**
 * One step of a join path: from the fact table to `gold.dim_store` on `store_id`, along the
 * reference the fact table declares, unless the fields say otherwise.
 *
 * @param overrides - The fields that differ.
 * @returns The step.
 */
export function joinStep(overrides: Partial<JoinStepOut> = {}): JoinStepOut {
  return {
    reference: "reference:3c2b1a09-8f7e-4d6c-9b5a-4e3d2c1b0a01",
    from_table: `table:${TABLE.uuid}`,
    from_name: "gold.sales.fact_sales",
    to_table: "table:0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d01",
    to_name: "gold.dim_store",
    from_columns: ["store_id"],
    to_columns: ["store_id"],
    direction: "many_to_one",
    fans_out: false,
    from_model_kind: "fact",
    from_grain: "one row per sale",
    to_model_kind: "dimension",
    to_grain: "one row per store",
    ...overrides,
  };
}

/**
 * What the join-path route answers, with some fields changed: one path of one step from the fact
 * table to `gold.dim_store`.
 *
 * @param overrides - The fields that differ.
 * @returns The answer.
 */
export function joinPaths(overrides: Partial<JoinPathsOut> = {}): JoinPathsOut {
  return { paths: [{ steps: [joinStep()] }], reason: null, more_paths: false, ...overrides };
}

/** The path of the table's lineage on the server. */
export const LINEAGE_PATH = "/api/v1/environments/prod/graph/lineage";

/** Where the fact table is defined: line 1 of a file in `analytics`, on GitHub. */
export const DEFINITION: TableDefinitionOut = {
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

/** The text of the file that defines the fact table. */
const SOURCE = "/* lakana\ngrain: one row per sale\n*/\nSELECT * FROM silver.sales\n";

/**
 * The definition with the file's text, with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The answer of `GET .../definition/file`.
 */
export function definitionFile(
  overrides: Partial<TableDefinitionFileOut> = {},
): TableDefinitionFileOut {
  return {
    ...DEFINITION,
    content: SOURCE,
    bytes: SOURCE.length,
    reason: null,
    message: null,
    ...overrides,
  };
}

/** A view in the place of the fact table: it reads `gold.orders`. */
export const VIEW: TableOut = table({
  kind: "VIEW",
  metadata_location: null,
  sql: "SELECT * FROM gold.orders",
  references: [{ id: "0c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f", name: "gold.orders" }],
});

/** The path of the queries of `prod` on the server. */
export const QUERIES_PATH = "/api/v1/environments/prod/queries";

/** The id of the preview's query run. */
export const QUERY_ID = "5b0e7c1a-3d2f-4e6a-9b8c-7d6e5f4a3b2c";

/**
 * A query run's status, as the server answers it.
 *
 * @param status - The state, in the server's upper case.
 * @param overrides - The fields that differ.
 * @returns The answer of `GET .../queries/{id}`.
 */
export function queryStatus(
  status: QueryRunStatus,
  overrides: Partial<QueryStatusOut> = {},
): QueryStatusOut {
  return { query_id: QUERY_ID, status, error_message: null, error_cause: null, ...overrides };
}

/**
 * The fact table's preview page: two rows, `customer_email` masked for the reader, a bidi
 * character in a note, a binary column and a struct whose fields are named `binary` and `cut`.
 */
export const RESULT: ResultPageOut = {
  columns: [
    { name: "sale_id", type: "int64" },
    { name: "customer_email", type: "string" },
    { name: "note", type: "string" },
    { name: "receipt", type: "binary" },
    { name: "extra", type: "struct<binary: int32, cut: bool>" },
  ],
  columns_cut: 0,
  masked_columns: [{ table: "gold.sales.fact_sales", column: "customer_email" }],
  masked_columns_cut: 0,
  rows: [
    ["1", "****", "x\u202Ey", { binary: 12 }, { binary: 3, cut: true }],
    ["2", "****", null, null, null],
  ],
  row_cut: [],
  row_count: 2,
  next_offset: null,
  duration_ms: 800,
  preview: { table: "gold.sales.fact_sales" },
};

/**
 * The preview page with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The page.
 */
export function result(overrides: Partial<ResultPageOut> = {}): ResultPageOut {
  return { ...RESULT, ...overrides };
}

/** The view's preview page: the worker names the masked column of the base table it read. */
export const VIEW_RESULT: ResultPageOut = result({
  masked_columns: [{ table: "gold.orders", column: "email" }],
});

/**
 * The routes the table page reads and writes for a person: the table, what they may do, the
 * record that they opened it, its health (with the readers only when asked for them), lineage
 * (the graph's and the table's run lineage), each check's history, its signal history, what
 * depends on it, where it is defined, its preview, which has finished at the first poll, and the
 * grants (on the table only), row filters and column masks of the Access tab. The person may do everything.
 *
 * @param person - The person's principal name.
 * @returns The routes.
 */
export function tableRoutes(person = "admin"): Record<string, FakeRoute> {
  return {
    [`GET ${TABLE_PATH}`]: { status: 200, body: TABLE },
    [`GET /api/v1/principals/${person}/permissions`]: {
      status: 200,
      body: permissions(person, ["READ_TABLE", "WRITE_TABLE", "DROP_TABLE", "SUBMIT_QUERY"]),
    },
    [`POST /api/v1/principals/${person}/recent`]: { status: 204 },
    // As the server: the names only when they are asked for (only an administrator may).
    [`GET ${TABLE_PATH}/health`]: (request) => ({
      status: 200,
      body: request.path.includes("readers=false") ? HEALTH : health({ readers: READERS }),
    }),
    // The grants on the table itself; none on its namespaces or the environment.
    [`GET ${GRANTS_PATH}`]: (request) => ({
      status: 200,
      body: request.path.includes("table=") ? GRANTS : [],
    }),
    [`GET /api/v1/row-filters`]: { status: 200, body: FILTERS },
    [`GET /api/v1/column-masks`]: { status: 200, body: MASKS },
    [`GET ${TABLE_PATH}/definition`]: { status: 200, body: DEFINITION },
    [`GET ${TABLE_PATH}/definition/file`]: { status: 200, body: definitionFile() },
    [`GET ${LINEAGE_PATH}`]: (request) => ({
      status: 200,
      body: request.path.includes("direction=upstream") ? UP : DOWN,
    }),
    [`GET ${TABLE_PATH}/lineage`]: { status: 200, body: RUN_LINEAGE },
    [`GET ${CHECKS_PATH}`]: { status: 200, body: CHECK_HISTORY },
    [`GET ${SIGNALS_PATH}`]: { status: 200, body: SIGNAL_HISTORY },
    [`GET ${IMPACT_PATH}`]: { status: 200, body: IMPACT },
    [`POST ${TABLE_PATH}/preview`]: { status: 202, body: { query_id: QUERY_ID } },
    [`GET ${QUERIES_PATH}/${QUERY_ID}`]: { status: 200, body: queryStatus("SUCCEEDED") },
    [`GET ${QUERIES_PATH}/${QUERY_ID}/result`]: { status: 200, body: RESULT },
    [`POST ${QUERIES_PATH}/${QUERY_ID}/cancel`]: { status: 200, body: queryStatus("CANCELLED") },
  };
}
