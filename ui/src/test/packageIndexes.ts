/**
 * What the server answers Settings › Package indexes with, for tests: indexes and their
 * credential's state per environment. No fixture carries a secret's value: the server never
 * answers one.
 *
 * @packageDocumentation
 */
import type { PackageIndexCredentialOut, PackageIndexOut } from "../api/packageIndexes";

/**
 * An index: `team` at the team's own index, with its password in the secret `team-index`, set in
 * dev.
 *
 * @param over - What differs.
 * @returns The index.
 */
export function anIndex(over: Partial<PackageIndexOut> = {}): PackageIndexOut {
  return {
    id: "5d1c3a7e-8f2b-4c6d-9e0a-1b2c3d4e5f60",
    name: "team",
    url: "https://pkgs.example.org/simple",
    credential_secret: "team-index",
    created_by: "0a9b8c7d-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
    created_at: "2026-11-03T09:15:00Z",
    updated_at: "2026-11-20T14:40:00Z",
    credential_environments: [aCredential()],
    ...over,
  };
}

/**
 * One environment's state of an index's secret: set in dev.
 *
 * @param over - What differs.
 * @returns The state.
 */
export function aCredential(
  over: Partial<PackageIndexCredentialOut> = {},
): PackageIndexCredentialOut {
  return { environment: "dev", state: "set", ...over };
}
