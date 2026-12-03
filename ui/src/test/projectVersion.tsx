/**
 * Renders a project version's page for tests, at its address, over the fake server.
 *
 * @packageDocumentation
 */
import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JSX } from "react";
import { createMemoryRouter, RouterProvider, useParams } from "react-router";

import ProjectVersionPage from "../jobs/ProjectVersionPage";
import { projectVersionPath } from "../jobs/paths";
import { aProjectVersion, DEPLOY_VERSION } from "./jobs";
import { type FakeRoute, fakeServer } from "./server";

/** The API path of the version `aProjectVersion` answers for. */
export const VERSION_API = `/api/v1/environments/prod/project-versions/${DEPLOY_VERSION}`;

/** The page's own address. */
export const VERSION_PAGE = projectVersionPath("prod", DEPLOY_VERSION);

/**
 * Loads the page's lazy chunks ahead of a file's tests (`beforeAll(preloadVersionChunks)`), so a
 * test waits only for the server's answers.
 */
export async function preloadVersionChunks(): Promise<void> {
  await Promise.all([
    import("../jobs/ProjectVersionEntries"),
    import("../jobs/ProjectVersionSource"),
  ]);
}

/**
 * The page for the address's environment and id, as the Jobs screen's route renders it.
 *
 * @returns The page.
 */
function VersionRoute(): JSX.Element {
  const { env = "", id = "" } = useParams();
  return <ProjectVersionPage environment={env} id={id} />;
}

/** What differs from the plain page. */
export interface VersionPageOptions {
  /** The address, the page's own by default. */
  readonly path?: string;
  /** Whether to render under StrictMode, which mounts every effect twice. */
  readonly strict?: boolean;
}

/**
 * Renders the page at an address, the fake server answering `routes` and, unless they say
 * otherwise, `aProjectVersion()` for the version.
 *
 * @param routes - What the server answers, by `METHOD path`.
 * @param options - The address and StrictMode.
 * @param options.path - The address.
 * @param options.strict - Whether to render under StrictMode.
 * @returns The fake server, the router and a user-event session.
 */
export function renderVersionPage(
  routes: Record<string, FakeRoute> = {},
  { path = VERSION_PAGE, strict = false }: VersionPageOptions = {},
) {
  const server = fakeServer({
    [`GET ${VERSION_API}`]: { status: 200, body: aProjectVersion() },
    ...routes,
  });
  const router = createMemoryRouter(
    [
      { path: "/jobs/:env/versions/:id", element: <VersionRoute /> },
      { path: "*", element: <p>Elsewhere</p> },
    ],
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />, { reactStrictMode: strict });
  return { server, router, user: userEvent.setup() };
}

/**
 * The version reads the server saw, as their path and query.
 *
 * @param server - The fake server.
 * @param server.sent - What it was sent.
 * @returns The reads of the version.
 */
export function versionReads(server: { sent: readonly { path: string }[] }): string[] {
  return server.sent.map((request) => request.path).filter((path) => path.startsWith(VERSION_API));
}
