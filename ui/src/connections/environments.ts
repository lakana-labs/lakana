/**
 * The environments of the Connections screen, each with whether it is protected, so the screen
 * marks a protected one as Queries and Jobs do.
 *
 * @packageDocumentation
 */
import { ApiError, type ConnectionEnvironmentOut, listConnectionEnvironments } from "../api";
import { listEnvironments } from "../api/environments";
import { serverBusy } from "../sign-in/messages";

/** An environment whose connections the person may read, and whether it is protected. */
export interface ConnectionEnvironment extends ConnectionEnvironmentOut {
  /** Whether it is protected, which the screen marks in words; null when that is not known. */
  readonly protected: boolean | null;
}

/**
 * Whether each environment the person may read is protected.
 *
 * @returns The answer by the environment's name.
 * @throws {ApiError} for a refusal.
 */
export async function readProtection(): Promise<ReadonlyMap<string, boolean>> {
  const readable = await listEnvironments();
  return new Map(readable.map((environment) => [environment.name, environment.protected]));
}

/**
 * Reads the environments whose connections the person may read and, beside them, which of the
 * environments are protected: the Connections answer does not say, the environments' list does.
 * Both need `READ_ENVIRONMENT`, so they name the same environments; of one that only the first
 * names the protection is not known. The second read only adds the mark: when it is unavailable
 * (a 5xx or no answer), every environment says that its protection is unknown, as on a
 * connection's page. Any other refusal is not "nothing known": a 401 reaches the sign-in flow, a
 * 403 is shown as the Connections answer's own 403 would be, since both reads need the same
 * right, and a busy server is shown with Try again, as a 429 is.
 *
 * @returns The environments, in the Connections answer's order.
 * @throws {ApiError} when the Connections answer is refused, or the second read is refused for
 * a reason other than being unavailable.
 */
export async function readConnectionEnvironments(): Promise<readonly ConnectionEnvironment[]> {
  const [listed, protection] = await Promise.all([
    listConnectionEnvironments(),
    readProtection().catch((error: unknown) => {
      // A 408, a 429 and a busy server are not "unavailable": they show the error, with Try again.
      const unavailable = error instanceof ApiError && (error.status === 0 || error.status >= 500);
      if (unavailable && !serverBusy(error)) {
        return new Map<string, boolean>();
      }
      throw error;
    }),
  ]);
  return listed.map((environment) => ({
    ...environment,
    protected: protection.get(environment.name) ?? null,
  }));
}
