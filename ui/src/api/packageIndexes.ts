/**
 * Package indexes: the private indexes the whole instance registers, which a project names by
 * URL, as Settings › Package indexes reads them.
 *
 * @remarks
 * An answer carries a credential secret's name and, per environment the reader may read, its
 * state; never a value. A request names a secret only by name, too. Adding and changing an index
 * ask for the passkey touch first when the last one is old; removing one does not.
 * @packageDocumentation
 */
import { api } from "./client";
import { guarded } from "./stepUpFirst";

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

/** An index to register, as `POST /api/v1/package-indexes` takes it. */
export interface PackageIndexCreate {
  /** Its name. */
  readonly name: string;
  /** `https://host/path`, without a user name or password. */
  readonly url: string;
  /** The name of the secret that holds `username` and `password`; null for none (left out). */
  readonly credential_secret: string | null;
}

/** The fields a change may name; a null secret clears it. Only the fields given change. */
export type PackageIndexChanges = Partial<{
  /** The new URL. */
  readonly url: string;
  /** The new secret's name; null for none. */
  readonly credential_secret: string | null;
}>;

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

/**
 * Registers a package index; the passkey is asked for first when the last touch is old.
 *
 * @param body - The index; a null secret is left out of the request.
 * @returns The index, with its credential's state per environment.
 */
export async function createPackageIndex(body: PackageIndexCreate): Promise<PackageIndexOut> {
  const { credential_secret: secret, ...rest } = body;
  return guarded<PackageIndexOut>(
    "POST",
    "/api/v1/package-indexes",
    secret === null ? rest : { ...rest, credential_secret: secret },
  );
}

/**
 * Changes a package index; the passkey is asked for first when the last touch is old.
 *
 * @param name - Its name.
 * @param changes - Only the fields that change; a null secret clears it.
 * @returns The index as changed.
 */
export async function updatePackageIndex(
  name: string,
  changes: PackageIndexChanges,
): Promise<PackageIndexOut> {
  return guarded<PackageIndexOut>("PATCH", indexPath(name), changes);
}

/**
 * Removes a package index. Projects whose lock names it stop running until it is registered
 * again; the server asks for no touch.
 *
 * @param name - Its name.
 * @returns When it is removed.
 */
export async function deletePackageIndex(name: string): Promise<void> {
  await api.request("DELETE", indexPath(name));
}
