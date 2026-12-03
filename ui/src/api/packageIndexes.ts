/**
 * Package indexes: the private indexes the whole instance registers, which a project names by
 * URL, as Settings › Package indexes reads them.
 *
 * @remarks
 * An answer carries a credential secret's name and, per environment the reader may read, its
 * state; never a value.
 * @packageDocumentation
 */
import { api } from "./client";

/** Whether an index's credential secret is set in one environment. Never a value. */
export interface PackageIndexCredentialOut {
  /** The environment's name. */
  readonly environment: string;
  /**
   * `set`: a secret of that name there is bound to this index; `not_bound`: one exists but is
   * not bound to this index, so a build there refuses it; `missing`: none.
   */
  readonly state: "set" | "not_bound" | "missing";
}

/** A registered package index, as `GET /api/v1/package-indexes/{name}` answers it. */
export interface PackageIndexOut {
  /** Its id. */
  readonly id: string;
  /** Its name. */
  readonly name: string;
  /** Its URL, in the stored form. */
  readonly url: string;
  /** The name of the secret that holds its credential; null for an index that asks for none. */
  readonly credential_secret: string | null;
  /** The id of who registered it; null when unknown. */
  readonly created_by: string | null;
  /** When it was registered. */
  readonly created_at: string;
  /** When it last changed. */
  readonly updated_at: string;
  /**
   * The secret's state in each environment the reader may read, in the server's order; empty
   * for an index without a secret or a reader of no environment, absent from an older server.
   */
  readonly credential_environments?: readonly PackageIndexCredentialOut[];
}

/**
 * The path of one index.
 *
 * @param name - Its name.
 * @returns The path, the name encoded.
 */
function indexPath(name: string): string {
  return `/api/v1/package-indexes/${encodeURIComponent(name)}`;
}

/**
 * Lists every registered package index.
 *
 * @returns The indexes.
 */
export async function listPackageIndexes(): Promise<readonly PackageIndexOut[]> {
  return api.request<readonly PackageIndexOut[]>("GET", "/api/v1/package-indexes");
}

/**
 * Reads one package index, for its page.
 *
 * @param name - Its name.
 * @returns The index.
 */
export async function getPackageIndex(name: string): Promise<PackageIndexOut> {
  return api.request<PackageIndexOut>("GET", indexPath(name));
}
