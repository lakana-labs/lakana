/**
 * Project versions: what one deploy recorded of a repository at one commit, as a project
 * version's page reads it.
 *
 * @remarks
 * Every SQL shown is recorded in the audit log (`SOURCE_VIEWED`), so the page reads the version
 * without any ({@link getProjectVersion}) and asks for one entry's SQL only when the person opens
 * it ({@link getVersionSource}). The manifest is the project's own and untrusted: the interface
 * reads only the keys typed here and tolerates any of them missing.
 * @packageDocumentation
 */
import { api, ApiError } from "./client";
import { environmentPath } from "./manage";

/**
 * Why an entry's SQL is not shown: the reader's rights (`restricted`), a file Lakana did not
 * record (`not_recorded`), one the credential scan has not reached (`not_scanned`) or did not
 * finish (`scan_incomplete`). A newer server may send another, with its sentence.
 */
export type ContentReason = "restricted" | "not_recorded" | "not_scanned" | "scan_incomplete";

/** One asset of a project version's manifest. */
export interface VersionAssetOut {
  /** The table it builds, dotted. */
  readonly table: string;
  /** Its file in the repository. */
  readonly path?: string;
  /** How it is materialized, such as `table` or `view`. */
  readonly materialize?: string;
  /** What it makes: a `table` (also when missing, and for a view), an `artifact` or a `model`. */
  readonly output?: string;
  /**
   * How a run writes the table, such as `replace` or `merge`; a newer one is shown as sent. A view
   * and an artifact carry one too, which means nothing for them. A version from an older release
   * may lack it.
   */
  readonly write?: string;
  /** Its metadata from the file's header, values that look like credentials hidden. */
  readonly metadata?: Readonly<Record<string, unknown>> | null;
  /** Its SQL; only in the answer of {@link getVersionSource} for this asset, when shown. */
  readonly sql?: string;
  /** How many tables its SQL reads that the reader may not read; 0 for none. */
  readonly hidden_references: number;
  /** Why its SQL is not shown (a {@link ContentReason}, or a newer server's); null when it is. */
  readonly content_reason: string | null;
  /** The server's sentence for that reason and what to do; null when the SQL is shown. */
  readonly content_message: string | null;
  /** How many values that look like credentials its SQL shows as `••••`. */
  readonly hidden_credentials: number;
  /** The server's sentence for why they are hidden; null for none. */
  readonly credential_message: string | null;
}

/** One check of a project version's manifest. */
export interface VersionCheckOut {
  /** Its name; two checks may share one. */
  readonly name: string;
  /** The table it checks, dotted. */
  readonly table: string;
  /** Its kind, such as `sql` or `not_null`. */
  readonly check?: string;
  /** Its file in the repository. */
  readonly path?: string;
  /** What a failure does: `block` (the default), `warn` or `keep`; a newer one is shown as sent. */
  readonly on_failure?: string;
  /** Its description; null when it has none or it has not been scanned. */
  readonly description?: string | null;
  /** Its SQL; only in the answer of {@link getVersionSource} for this check, when shown. */
  readonly sql?: string;
  /** How many tables its SQL reads that the reader may not read; 0 for none. */
  readonly hidden_references: number;
  /** Why its SQL is not shown (a {@link ContentReason}, or a newer server's); null when it is. */
  readonly content_reason: string | null;
  /** The server's sentence for that reason and what to do; null when the SQL is shown. */
  readonly content_message: string | null;
  /** How many values that look like credentials its SQL shows as `••••`. */
  readonly hidden_credentials: number;
  /** The server's sentence for why they are hidden; null for none. */
  readonly credential_message: string | null;
}

/** A project version, as `GET /api/v1/environments/{env}/project-versions/{id}` answers it. */
export interface ProjectVersionOut {
  /** Its id. */
  readonly id: string;
  /** Its environment. */
  readonly environment: string;
  /** Its repository. */
  readonly repository: string;
  /** The commit it was built from, whole. */
  readonly commit_sha: string;
  /** The id of who first deployed it; null when unknown. */
  readonly deployed_by: string | null;
  /** That person's name; null once the account is deleted, absent from an older server. */
  readonly deployed_by_name?: string | null;
  /** When it was first recorded. */
  readonly created_at: string;
  /** What it holds, as the reader may see it; any key may be missing. */
  readonly manifest: {
    /** Its assets, in the project's order. */
    readonly assets?: readonly VersionAssetOut[];
    /** Its checks, in the project's order. */
    readonly checks?: readonly VersionCheckOut[];
    /** The names of the package indexes its builds install from. */
    readonly package_indexes?: readonly string[];
  };
}

/** The one entry whose SQL is asked for: an asset by its table, a check by its name. */
export type SourceEntry = {
  /** Whether it is an asset or a check. */
  readonly kind: "asset" | "check";
  /** The asset's table or the check's name, exactly as the manifest writes it. */
  readonly name: string;
};

/**
 * The path of one version.
 *
 * @param environment - Its environment.
 * @param id - Its id.
 * @returns The path, each part encoded.
 */
function versionPath(environment: string, id: string): string {
  return environmentPath(environment, `/project-versions/${encodeURIComponent(id)}`);
}

/**
 * Reads a project version without any SQL (`?sql=false`), so the read records nothing in the
 * audit log; each entry still says whether its SQL would be shown, and why not.
 *
 * @param environment - The version's environment.
 * @param id - The version's id.
 * @returns The version.
 * @throws {ApiError} for a refusal: 403 without read access to the environment, 404 for a
 *   version the environment does not have.
 */
export function getProjectVersion(environment: string, id: string): Promise<ProjectVersionOut> {
  return api.request<ProjectVersionOut>("GET", `${versionPath(environment, id)}?sql=false`);
}

/**
 * Reads the SQL of one asset (`?asset=`) or check (`?check=`) of a project version. The server
 * records the view in the audit log, so call it only when the person opens that source. The
 * entry is found in the answer as the server finds it: the asset whose table, or the first check
 * whose name, is exactly the one asked for.
 *
 * @param environment - The version's environment.
 * @param id - The version's id.
 * @param entry - The asset or check.
 * @returns That entry, with its SQL when it is shown.
 * @throws {ApiError} for a refusal: 404 for an entry the version does not have; 503 when the
 *   view could not be recorded in the audit log, and then no SQL.
 */
export async function getVersionSource(
  environment: string,
  id: string,
  entry: SourceEntry,
): Promise<VersionAssetOut | VersionCheckOut> {
  const query = new URLSearchParams({ [entry.kind]: entry.name });
  const version = await api.request<ProjectVersionOut>(
    "GET",
    `${versionPath(environment, id)}?${query.toString()}`,
  );
  const found =
    entry.kind === "asset"
      ? version.manifest.assets?.find((asset) => asset.table === entry.name)
      : version.manifest.checks?.find((check) => check.name === entry.name);
  if (found === undefined) {
    // The server answers 404 for an entry it does not have; an answer without it says the same.
    throw new ApiError(
      404,
      "not_found",
      `No ${entry.kind} '${entry.name}' in this project version.`,
    );
  }
  return found;
}
