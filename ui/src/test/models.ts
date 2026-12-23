/**
 * What the server answers the Models area with, for tests: the model `gold.churn_model` of `prod`
 * with seven versions (3 is the champion, 5 the challenger, 6 a pickle, 2 deleted), its pointers
 * and their moves, the running A/B test `retention_jan` with its history and group sizes, and
 * routes that serve them.
 *
 * @packageDocumentation
 */
import type { ColumnProfileOut } from "../api/profiles";
import type { ResultPageOut } from "../api/table";
import type {
  AbTestHistoryEntryOut,
  AbTestOut,
  AbTestRunOut,
  ModelOut,
  ModelPointerMoveOut,
  ModelComparisonOut,
  ModelDriftOut,
  ModelPointerOut,
  ModelProfileOut,
  ModelVersionOut,
} from "../api/models";

import { version as artifactVersionOf } from "./artifacts";
import { readableRoute } from "./connections";
import { TREE } from "./catalog";
import type { FakeAnswer, FakeRoute } from "./server";

/** The model's path on the server. */
export const MODEL_API = "/api/v1/environments/prod/namespaces/gold/models/churn_model";

/** The model's path as an artifact, where its files are read. */
export const ARTIFACT_API = "/api/v1/environments/prod/namespaces/gold/artifacts/churn_model";

/**
 * The model `gold.churn_model`: seven versions, a champion and a challenger, one pickle, the
 * challenger needing a look.
 *
 * @param over - The fields that differ.
 * @returns The model.
 */
export function aModel(over: Partial<ModelOut> = {}): ModelOut {
  return {
    name: "churn_model",
    namespace: "gold",
    uuid: "0d6f1c2a-8b3e-4c5d-9e7f-1a2b3c4d5e6f",
    current_version: 7,
    versions: 7,
    latest_format: "skops",
    runs_code_versions: 1,
    defined_by: null,
    pointers: { champion: 3, challenger: 5 },
    trained_at: "2026-12-10T06:00:00Z",
    drift: {
      state: "fired",
      fired: 2,
      checked_at: "2026-12-11T05:00:00Z",
      run_id: "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
      version: 5,
    },
    ...over,
  };
}

/**
 * A version of the model, as a listing shows it: skops, trained by the nightly run, with three
 * metrics.
 *
 * @param version - The number.
 * @param over - The fields that differ.
 * @returns The version.
 */
export function aVersion(version: number, over: Partial<ModelVersionOut> = {}): ModelVersionOut {
  return {
    version,
    manifest_sha256: "c0ffee00c0ffee00c0ffee00c0ffee00c0ffee00c0ffee00c0ffee00c0ffee00",
    size_bytes: 48_213,
    file_count: 1,
    is_directory: false,
    task_run_id: "7b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
    run_id: "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
    project_version_id: "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
    commit_sha: "4f9d2a7c81b3e5f60718293a4b5c6d7e8f901234",
    created_by: "deploy-bot",
    created_at: `2026-12-0${String(Math.min(version, 9))}T06:00:00Z`,
    deleted_at: null,
    deleted_by: null,
    format: "skops",
    runs_code: false,
    library: "scikit-learn",
    library_version: "1.7.2",
    model_class: "sklearn.ensemble.GradientBoostingClassifier",
    features: [],
    training_sets: [],
    inputs: [],
    restricted: [],
    params: { n_estimators: 200, learning_rate: 0.05 },
    metrics: { auc: 0.871, precision: 0.64, recall: 0.58, log_loss: 0.33 },
    tracked: true,
    pointers: [],
    drift: null,
    ...over,
  };
}

/**
 * What version 7 was trained on, as a reader of `gold` sees it, and its newest scoring run, in
 * which one feature fired: the training set `train` on the
 * spine `gold.churn_labels` with the feature table `gold.customer_features`, the input
 * `gold.plans`, and three features. The third, `monthly_spend`, comes from a table the reader may
 * not read, so the record names no table for it.
 */
export const TRAINED: Partial<ModelVersionOut> = {
  drift: {
    state: "fired",
    fired: 1,
    checked_at: "2026-12-11T05:00:00Z",
    run_id: "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
    version: 7,
  },
  features: [
    { name: "tenure_months", type: "int" },
    { name: "plan", type: "string" },
    { name: "monthly_spend", type: "double" },
  ],
  training_sets: [
    {
      parameter: "train",
      spine: "gold.churn_labels",
      time: "as_of",
      tables: [
        {
          table: "gold.customer_features",
          key: ["customer_id"],
          time: "updated_at",
          columns: ["tenure_months", "plan"],
        },
      ],
    },
  ],
  inputs: [
    {
      parameter: "train",
      name: "gold.churn_labels",
      kind: "training_set",
      snapshots: {
        "gold.churn_labels": "4589123456789012345",
        "gold.customer_features": "4589123456789012346",
      },
      version: null,
    },
    {
      parameter: "plans",
      name: "gold.plans",
      kind: "table",
      snapshots: { "gold.plans": null },
      version: null,
    },
  ],
};

/**
 * A feature's training profile.
 *
 * @param name - The feature.
 * @param over - The fields that differ.
 * @returns The column's profile: a number of 120,000 rows with 1,200 empty.
 */
export function aColumnProfile(
  name: string,
  over: Partial<ColumnProfileOut> = {},
): ColumnProfileOut {
  return {
    name,
    kind: "number",
    rows: 120_000,
    nulls: 1_200,
    counts_only: false,
    quantiles: Array.from({ length: 101 }, (_, index) => index),
    mean: 31.4,
    top: null,
    other: null,
    distinct: 101,
    values_hidden: false,
    ...over,
  };
}

/**
 * Version 7's training profile: ready, one training set of 120,000 rows; `monthly_spend` was
 * profiled as counts only.
 *
 * @param over - The fields that differ.
 * @returns The profile.
 */
export function aProfile(over: Partial<ModelProfileOut> = {}): ModelProfileOut {
  return {
    version: 7,
    state: "ready",
    profiled_at: "2026-12-10T06:10:00Z",
    training_sets: [
      {
        parameter: "train",
        rows: 120_000,
        sampled: null,
        columns: [
          aColumnProfile("tenure_months"),
          aColumnProfile("plan", {
            kind: "category",
            quantiles: null,
            mean: null,
            top: [
              { value: "monthly", count: 84_000 },
              { value: "yearly", count: 34_800 },
            ],
            other: 0,
            distinct: 2,
          }),
          aColumnProfile("monthly_spend", {
            counts_only: true,
            quantiles: null,
            mean: null,
            distinct: null,
          }),
        ],
      },
    ],
    ...over,
  };
}

/** The model's seven versions, newest first: 6 a pickle, 5 the challenger, 3 the champion, 2 deleted. */
export const VERSIONS: readonly ModelVersionOut[] = [
  aVersion(7, TRAINED),
  aVersion(6, { format: "pickle", runs_code: true, library: "scikit-learn" }),
  aVersion(5, {
    pointers: ["challenger"],
    drift: {
      state: "fired",
      fired: 2,
      checked_at: "2026-12-11T05:00:00Z",
      run_id: "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
      version: 5,
    },
  }),
  aVersion(4),
  aVersion(3, {
    pointers: ["champion"],
    drift: {
      state: "ok",
      fired: 0,
      checked_at: "2026-12-11T05:00:00Z",
      run_id: "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
      version: 3,
    },
  }),
  aVersion(2, { deleted_at: "2026-12-05T09:00:00Z", deleted_by: "ana.nowak" }),
  aVersion(1),
];

/** The newest scoring run of version 7, the champion's. */
export const NEWEST_RUN = "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d";

/** The scoring run before it. */
export const EARLIER_RUN = "8b7a6d5c-4f3e-4a2b-1c0d-9e8f7a6b5c4d";

/**
 * A drift result of version 7: the feature `tenure_months` of the scoring set `customers` in
 * the newest run, steady, judged against the training data.
 *
 * @param over - The fields that differ.
 * @returns The result.
 */
export function aDriftResult(over: Partial<ModelDriftOut> = {}): ModelDriftOut {
  return {
    id: "d1e2f3a4-b5c6-4d7e-8f9a-0b1c2d3e4f5a",
    version: 7,
    pointer: "champion",
    run_id: NEWEST_RUN,
    kind: "feature",
    column: "tenure_months",
    segment: null,
    state: "ok",
    measure: "psi",
    observed: {
      measure: "psi",
      psi: 0.04,
      null_rate: 0.01,
      rows: 48_000,
      nulls: 480,
      median: 24,
      kind: "number",
    },
    band: {
      threshold: 0.2,
      null_rate: 0.01,
      null_rate_shift: 0.1,
      median: 23,
      reference: "training",
    },
    alert: null,
    table: "gold.churn_scores",
    scoring_set: "customers",
    snapshots: { "gold.customers": "4589123456789012399" },
    observed_at: "2026-12-11T05:00:00Z",
    ...over,
  };
}

/**
 * A pointer as it stands.
 *
 * @param pointer - Its name.
 * @param version - The version it names.
 * @returns The pointer.
 */
export function aPointer(pointer: string, version: number): ModelPointerOut {
  return {
    pointer,
    version,
    set_at: "2026-12-08T09:30:00Z",
    commit_sha: "4f9d2a7c81b3e5f60718293a4b5c6d7e8f901234",
    deployed_by: "ana.nowak",
    project_version_id: "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  };
}

/** The champion's two moves, newest first: set on 1, moved to 3. */
const CHAMPION_MOVES: readonly ModelPointerMoveOut[] = [
  {
    pointer: "champion",
    from: 1,
    to: 3,
    change: "moved",
    at: "2026-12-08T09:30:00Z",
    commit_sha: "4f9d2a7c81b3e5f60718293a4b5c6d7e8f901234",
    deployed_by: "ana.nowak",
    project_version_id: "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  },
  {
    pointer: "champion",
    from: null,
    to: 1,
    change: "set",
    at: "2026-12-01T09:30:00Z",
    commit_sha: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
    deployed_by: "ana.nowak",
    project_version_id: "3c4d5e6f-7a8b-4c9d-8e1f-2a3b4c5d6e7f",
  },
];

/**
 * The A/B test `retention_jan`: running, the challenger on 10 %, with the newest run's sizes.
 *
 * @param over - The fields that differ.
 * @returns The test.
 */
export function anAbTest(over: Partial<AbTestOut> = {}): AbTestOut {
  return {
    name: "retention_jan",
    status: "running",
    arms: { challenger: 1000 },
    started_at: "2026-12-08T09:30:00Z",
    started_commit: "4f9d2a7c81b3e5f60718293a4b5c6d7e8f901234",
    started_by: "ana.nowak",
    ended_at: null,
    sizes: {
      run_id: "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
      recorded_at: "2026-12-11T05:00:00Z",
      arms: [
        { arm: "challenger", table: "gold.churn_scores", entities: 4_812, rows: 4_812 },
        { arm: "champion", table: "gold.churn_scores", entities: 43_390, rows: 43_390 },
      ],
    },
    hidden_tables: 0,
    ...over,
  };
}

/** The test's changes, newest first: started at 5 %, then 10 %. */
const AB_HISTORY: readonly AbTestHistoryEntryOut[] = [
  {
    change: "share_changed",
    before: { challenger: 500 },
    after: { challenger: 1000 },
    moved_share: 500,
    at: "2026-12-10T09:30:00Z",
    commit_sha: "4f9d2a7c81b3e5f60718293a4b5c6d7e8f901234",
    deployed_by: "ana.nowak",
  },
  {
    change: "started",
    before: null,
    after: { challenger: 500 },
    moved_share: 500,
    at: "2026-12-08T09:30:00Z",
    commit_sha: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
    deployed_by: "ana.nowak",
  },
];

/** The sizes of the test's newest scoring run, one row per arm. */
const AB_RUNS: readonly AbTestRunOut[] = [
  {
    run_id: "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
    recorded_at: "2026-12-11T05:00:00Z",
    table: "gold.churn_scores",
    arm: "challenger",
    entities: 4_812,
    rows: 4_812,
  },
  {
    run_id: "9c8b7a6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
    recorded_at: "2026-12-11T05:00:00Z",
    table: "gold.churn_scores",
    arm: "champion",
    entities: 43_390,
    rows: 43_390,
  },
];

/**
 * A version's files, as the artifact's version route answers them: one file, `model.skops`.
 *
 * @param version - The number.
 * @returns The answer.
 */
export function artifactVersion(version: number): FakeAnswer {
  return {
    status: 200,
    body: {
      ...artifactVersionOf({
        version,
        manifest_sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        size_bytes: 48_213,
        file_count: 1,
        is_directory: false,
        created_by: "deploy-bot",
      }),
      files: [
        {
          path: "model.skops",
          size: 48_213,
          sha256: "5d41402abc4b2a76b9719d911017c592b1c5e8f0a3d2e4c6b8a0f1e2d3c4b5a6",
        },
      ],
      deleted_versions: [],
      actions: [],
    },
  };
}

/**
 * A page of a list, as the model routes answer it.
 *
 * @param items - The rows.
 * @param next - The next page's cursor; none by default.
 * @returns The answer.
 */
export function pageOf(items: readonly unknown[], next: string | null = null): FakeAnswer {
  return { status: 200, body: { items, next_cursor: next } };
}

/**
 * The routes of the Models area for `prod/gold.churn_model`: the environments and the tree,
 * the list, the model, its versions and pointers, the champion's moves and the test.
 *
 * @param over - Routes that differ.
 * @returns The routes.
 */
export function modelRoutes(over: Record<string, FakeRoute> = {}): Record<string, FakeRoute> {
  return {
    "GET /api/v1/environments": readableRoute(["dev", "prod"], ["prod"]),
    "GET /api/v1/tables/tree": { status: 200, body: TREE },
    "GET /api/v1/environments/prod/models": pageOf([aModel()]),
    [`GET ${MODEL_API}`]: { status: 200, body: aModel() },
    [`GET ${MODEL_API}/versions`]: pageOf(VERSIONS),
    [`GET ${MODEL_API}/versions/3`]: { status: 200, body: VERSIONS[4] },
    [`GET ${MODEL_API}/versions/5`]: { status: 200, body: VERSIONS[2] },
    [`GET ${MODEL_API}/versions/7`]: { status: 200, body: VERSIONS[0] },
    [`GET ${MODEL_API}/versions/7/profile`]: { status: 200, body: aProfile() },
    [`GET ${ARTIFACT_API}/versions/5`]: artifactVersion(5),
    [`GET ${ARTIFACT_API}/versions/7`]: artifactVersion(7),
    [`GET ${MODEL_API}/pointers`]: pageOf([aPointer("challenger", 5), aPointer("champion", 3)]),
    [`GET ${MODEL_API}/pointers/champion/history`]: pageOf(CHAMPION_MOVES),
    [`GET ${MODEL_API}/ab-tests`]: pageOf([
      anAbTest(),
      anAbTest({
        name: "retention_dec",
        status: "ended",
        arms: { challenger: 500 },
        started_at: "2026-11-20T09:30:00Z",
        ended_at: "2026-12-08T09:30:00Z",
        sizes: null,
      }),
    ]),
    [`GET ${MODEL_API}/ab-tests/retention_jan`]: { status: 200, body: anAbTest() },
    [`GET ${MODEL_API}/ab-tests/retention_jan/history`]: pageOf(AB_HISTORY),
    [`GET ${MODEL_API}/ab-tests/retention_jan/runs`]: {
      status: 200,
      body: { items: AB_RUNS, next_cursor: null, hidden_tables: 0 },
    },
    [`GET ${MODEL_API}/comparisons`]: {
      status: 200,
      body: { items: [], next_cursor: null, truncated: false },
    },
    ...over,
  };
}

/** The 403 every route under a model answers alike, whether or not the model exists. */
export const REFUSED: FakeRoute = {
  status: 403,
  body: {
    type: "PermissionDenied",
    detail: "You may not read gold.churn_model in prod. Ask an administrator for READ_TABLE on it.",
  },
};

/** The 404 a route under a model answers a reader of the name when nothing has it. */
export const MISSING: FakeRoute = {
  status: 404,
  body: { type: "NotFoundError", detail: "No model gold.churn_model in prod." },
};

/** The champion against the challenger, as `lakana.compare` wrote it by `model_pointer`. */
export const METRICS: ModelComparisonOut = {
  table: "gold.churn_comparison",
  kind: "metrics",
  by: ["model_pointer"],
  columns: ["model_pointer", "prediction", "metric", "value", "rows"],
};

/** The arms of `retention_jan`, as `lakana.compare_groups` wrote them by `ab_group`. */
export const GROUPS: ModelComparisonOut = {
  table: "gold.churn_ab_result",
  kind: "groups",
  by: ["ab_group"],
  columns: [
    "ab_group",
    "rows",
    "open",
    "missing",
    "value",
    "difference",
    "lower",
    "upper",
    "relative",
    "state",
  ],
};

/**
 * A page of rows, as the preview reads it.
 *
 * @param columns - The columns' names and types.
 * @param rows - The rows.
 * @param over - The fields that differ.
 * @returns The page.
 */
export function rowsPage(
  columns: readonly (readonly [string, string])[],
  rows: readonly (readonly unknown[])[],
  over: Partial<ResultPageOut> = {},
): ResultPageOut {
  return {
    columns: columns.map(([name, type]) => ({ name, type })),
    columns_cut: 0,
    masked_columns: [],
    masked_columns_cut: 0,
    rows,
    row_cut: [],
    row_count: rows.length,
    next_offset: null,
    duration_ms: 120,
    preview: { table: "gold.churn_comparison" },
    ...over,
  };
}

/** The columns of `gold.churn_comparison`. */
export const METRIC_COLUMNS = [
  ["model_pointer", "string"],
  ["prediction", "string"],
  ["metric", "string"],
  ["value", "double"],
  ["rows", "int64"],
] as const;

/** The champion's and the challenger's AUC and log loss. */
export const METRIC_ROWS = rowsPage(METRIC_COLUMNS, [
  ["champion", "churn_score", "auc", 0.842, "48210"],
  ["challenger", "churn_score", "auc", 0.871, "5120"],
  ["champion", "churn_score", "log_loss", 0.351, "48210"],
  ["challenger", "churn_score", "log_loss", 0.33, "5120"],
]);

/** The columns of `gold.churn_ab_result`. */
export const GROUP_COLUMNS = [
  ["ab_group", "string"],
  ["rows", "int64"],
  ["open", "int64"],
  ["missing", "int64"],
  ["value", "double"],
  ["difference", "double"],
  ["lower", "double"],
  ["upper", "double"],
  ["relative", "double"],
  ["state", "string"],
] as const;

/** The control, the challenger arm and a holdout of too few rows. */
export const GROUP_ROWS = rowsPage(GROUP_COLUMNS, [
  ["control", "9000", "310", "12", 0.112, null, null, null, null, "ok"],
  ["challenger", "1000", "40", "3", 0.094, -0.018, -0.037, 0.001, -0.1607, "ok"],
  ["holdout", "21", "2", "0", 0.095, null, null, null, null, "too_few"],
]);
