/**
 * Home's lists for the signed-in person: Needs your attention, Your work and Get started.
 *
 * @packageDocumentation
 */
import { api } from "./client";
import { guarded } from "./stepUpFirst";

/** What a row of Needs your attention is about. */
export type AttentionKind =
  | "run_failed"
  | "deploy_failed"
  | "table_late"
  | "check_failed"
  | "query_failed"
  | "recovery_link_open"
  | "worker_lost"
  | "credential_stored"
  | "legacy_name";

/** The line a `credential_stored` row is about. */
interface StoredCredentialOut {
  /** What {@link markCredentialRotated} takes. */
  readonly id: string;
  /** The repository. */
  readonly repository: string;
  /** The file's path in the repository. */
  readonly path: string;
  /** The line, from 1. */
  readonly line: number;
  /** The id of the gitleaks rule that matched, such as `aws-access-token`. */
  readonly rule: string;
  /** The commit of the newest stored version that holds it. */
  readonly commit: string;
  /** How many stored versions hold it. */
  readonly versions: number;
  /** `rotate` when the person may manage the environment, so may mark it rotated. */
  readonly actions: readonly string[];
}

/** One row of Needs your attention. */
export interface AttentionItemOut {
  /** What happened. */
  readonly kind: AttentionKind;
  /** The environment's name; null for a recovery link and a worker. */
  readonly environment: string | null;
  /**
   * The object's name, such as a job, the repository of a failed deploy, a dotted table name or
   * a worker's host.
   */
  readonly title: string;
  /**
   * The object the row opens: a run's, deploy's, query's, link's or worker's id, or a table
   * name; for a failure in a row, the newest.
   */
  readonly ref: string;
  /** When it happened; for a failure in a row, when the newest ended. */
  readonly at: string;
  /** How many times in a row the job, deploy or check failed; 1 for every other kind. */
  readonly count: number;
  /** When the first of those failures ended; null when `count` is 1. */
  readonly since: string | null;
  /** For `credential_stored`, the file, line, rule and commit; null or absent otherwise. */
  readonly credential?: StoredCredentialOut | null;
  /**
   * For `legacy_name` (a namespace or table name with a dot inside one part, which no query can
   * name), the command that renames it; null or absent for every other kind.
   */
  readonly command?: string | null;
}

/** Needs your attention, as `GET /api/v1/home/attention` answers it. */
export interface AttentionOut {
  /** At most 50 rows, newest first. */
  readonly items: readonly AttentionItemOut[];
  /** The cursor of the next page; null when no rows were left out. */
  readonly next_cursor: string | null;
}

/** Where one of the person's repositories is deployed. */
interface WorkEnvironmentOut {
  /** The environment's name. */
  readonly environment: string;
  /** How the newest deploy there ended, or null when none is recorded. */
  readonly last_deploy_status: string | null;
  /** When that deploy ended, or was requested while it has not. */
  readonly last_deploy_at: string | null;
}

/** A repository the person created or deployed. */
export interface WorkRepositoryOut {
  /** The repository's name. */
  readonly name: string;
  /** The environments the person may read where it is deployed. */
  readonly environments: readonly WorkEnvironmentOut[];
}

/** A job of one of the person's repositories. */
interface WorkJobOut {
  /** The environment's name. */
  readonly environment: string;
  /** The repository's name. */
  readonly repository: string;
  /** The job's name. */
  readonly job: string;
  /** The state of its newest run, or null before the first. */
  readonly last_run_status: string | null;
  /** When that run was started. */
  readonly last_run_at: string | null;
}

/** Your work, as `GET /api/v1/home/work` answers it. */
export interface WorkOut {
  /** At most 20 repositories, the most recently deployed first. */
  readonly repositories: readonly WorkRepositoryOut[];
  /** At most 20 of their jobs, the most recently run first. */
  readonly jobs: readonly WorkJobOut[];
}

/** A step of Get started. */
export type GetStartedStepId =
  | "connect_repository"
  | "invite_team"
  | "add_passkey"
  | "deploy_project"
  | "deploy_project_local"
  | "ci_deploy"
  | "open_table"
  | "run_query";

/** One row of Get started. */
interface GetStartedStepOut {
  /** The step. */
  readonly id: GetStartedStepId;
  /** Whether the server's state shows it done. */
  readonly done: boolean;
}

/** Get started, as `GET /api/v1/home/get-started` answers it. */
export interface GetStartedOut {
  /** `admin`, `deployer`, `reader` or `none`. */
  readonly audience: "admin" | "deployer" | "reader" | "none";
  /** Whether the server runs in local mode. */
  readonly local: boolean;
  /** The rows in order; empty for `none`. */
  readonly steps: readonly GetStartedStepOut[];
  /** Whether the person hid the list. */
  readonly hidden: boolean;
  /** Whether every step is done. */
  readonly complete: boolean;
}

/**
 * Reads what needs the person's attention; a background request, since Home polls it.
 *
 * @returns The rows and whether more were left out.
 */
export async function getAttention(): Promise<AttentionOut> {
  return api.request<AttentionOut>("GET", "/api/v1/home/attention?limit=50", undefined, {
    background: true,
  });
}

/**
 * Reads the person's repositories and their jobs.
 *
 * @returns The work; two empty lists for a person who may not deploy.
 */
export async function getWork(): Promise<WorkOut> {
  return api.request<WorkOut>("GET", "/api/v1/home/work");
}

/**
 * Reads the person's Get started list.
 *
 * @returns The steps and whether the list is hidden or complete.
 */
export async function getGetStarted(): Promise<GetStartedOut> {
  return api.request<GetStartedOut>("GET", "/api/v1/home/get-started");
}

/** What marking a stored credential rotated did. */
export interface StoredCredentialRotatedOut {
  /** How many stored versions' rows were marked; 0 when someone marked them before. */
  readonly marked: number;
}

/**
 * Says that a stored credential was rotated, so Needs your attention no longer lists it. The
 * server records it in the audit log and asks for a fresh passkey touch first (step-up), which
 * {@link guarded} asks for before the request.
 *
 * @param environment - The environment.
 * @param id - The row's `credential.id`.
 * @returns How many rows were marked.
 * @throws {ApiError} for a refusal: 403 without the right to manage the environment, 404 for a
 *   row that is gone.
 */
export function markCredentialRotated(
  environment: string,
  id: string,
): Promise<StoredCredentialRotatedOut> {
  return guarded<StoredCredentialRotatedOut>(
    "POST",
    `/api/v1/environments/${encodeURIComponent(environment)}/stored-credentials/${encodeURIComponent(id)}/rotated`,
  );
}
