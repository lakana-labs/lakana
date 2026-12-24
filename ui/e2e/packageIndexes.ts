/**
 * Stubs for the end-to-end tests of Settings › Package indexes: the index `corp` (its credential
 * in the secret `corp-pypi`: set in dev, there but not bound to it in prod, missing in test) and
 * `public` (no credential); Add index, which registers `team-pypi` (201, added to the list),
 * Edit (the URL changed) and Remove (204, gone from the list).
 *
 * @packageDocumentation
 */
import type { Page, Route } from "@playwright/test";

import type { PackageIndexOut } from "../src/api/packageIndexes";
import { listPage } from "./listPage";

/** The index with a credential. */
export const CORP = "corp";

/** Its secret's name; never a value. */
export const CORP_SECRET = "corp-pypi";

/** The name Add index registers in the walks. */
export const NEW_INDEX = "team-pypi";

/** The paths {@link stubPackageIndexes} answers, beside those of `session.ts`. */
export const PACKAGE_INDEXES_STUBBED = [
  "/api/v1/package-indexes",
  `/api/v1/package-indexes/${CORP}`,
  "/api/v1/package-indexes/public",
  `/api/v1/package-indexes/${NEW_INDEX}`,
  "/api/v1/sign-in/step-up/options",
  "/api/v1/sign-in/step-up",
];

/** `corp`, as its page reads it. */
const CORP_INDEX: PackageIndexOut = {
  id: "5d1c9e2a-7b3f-4e60-9a84-1c2d3e4f5a6b",
  name: CORP,
  url: "https://pypi.corp.example/simple",
  credential_secret: CORP_SECRET,
  created_by: "0c1d2e3f-4a5b-4c6d-8e7f-90a1b2c3d4e5",
  created_at: "2026-11-20T09:00:00Z",
  updated_at: "2026-11-25T14:30:00Z",
  credential_environments: [
    { environment: "dev", state: "set" },
    { environment: "prod", state: "not_bound" },
    { environment: "test", state: "missing" },
  ],
};

/** `public`, a mirror that asks for no credential. */
const PUBLIC_INDEX: PackageIndexOut = {
  id: "6e2d0f3b-8c40-4f71-8b95-2d3e4f5a6b7c",
  name: "public",
  url: "https://pypi.mirror.example/simple",
  credential_secret: null,
  created_by: null,
  created_at: "2026-11-18T08:00:00Z",
  updated_at: "2026-11-18T08:00:00Z",
  credential_environments: [],
};

/**
 * Fulfils a route with JSON.
 *
 * @param route - The route.
 * @param json - The body.
 * @param status - The status.
 * @returns When fulfilled.
 */
function answer(route: Route, json: unknown, status = 200): Promise<void> {
  return route.fulfill({ status, json });
}

/**
 * Answers the list, each index's page, Add index, Edit and Remove; what a write changes shows
 * in the reads after it. Register it after `signInAsAdmin`, with the passkey ceremony stubbed
 * (`stubStepUpCeremony`) where a walk adds or edits.
 *
 * @param page - The page.
 */
export async function stubPackageIndexes(page: Page): Promise<void> {
  let indexes: PackageIndexOut[] = [CORP_INDEX, PUBLIC_INDEX];
  await page.route(
    (url) => url.pathname === "/api/v1/package-indexes",
    (route) => {
      const request = route.request();
      if (request.method() !== "POST") return answer(route, listPage(indexes));
      const body = request.postDataJSON() as {
        name: string;
        url: string;
        credential_secret?: string;
      };
      const made: PackageIndexOut = {
        id: "7f3e1a4c-9d51-4a82-9ca6-3e4f5a6b7c8d",
        name: body.name,
        url: body.url,
        credential_secret: body.credential_secret ?? null,
        created_by: "0c1d2e3f-4a5b-4c6d-8e7f-90a1b2c3d4e5",
        created_at: "2026-12-03T10:00:00Z",
        updated_at: "2026-12-03T10:00:00Z",
        credential_environments:
          body.credential_secret === undefined
            ? []
            : ["dev", "prod", "test"].map((environment) => ({
                environment,
                state: "missing" as const,
              })),
      };
      indexes = [...indexes, made];
      return answer(route, made, 201);
    },
  );
  await page.route(
    (url) => url.pathname.startsWith("/api/v1/package-indexes/"),
    (route) => {
      const request = route.request();
      const name = decodeURIComponent(
        new URL(request.url()).pathname.slice("/api/v1/package-indexes/".length),
      );
      const found = indexes.find((index) => index.name === name);
      if (found === undefined) {
        return answer(
          route,
          { code: "not_found", detail: `Package index '${name}' does not exist.` },
          404,
        );
      }
      if (request.method() === "DELETE") {
        indexes = indexes.filter((index) => index !== found);
        return route.fulfill({ status: 204 });
      }
      if (request.method() === "PATCH") {
        const changed = {
          ...found,
          ...(request.postDataJSON() as Partial<PackageIndexOut>),
          updated_at: "2026-12-03T10:05:00Z",
        };
        indexes = indexes.map((index) => (index === found ? changed : index));
        return answer(route, changed);
      }
      return answer(route, found);
    },
  );
}
