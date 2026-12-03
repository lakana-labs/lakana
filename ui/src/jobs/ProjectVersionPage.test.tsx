import { screen, waitFor, within } from "@testing-library/react";
import i18next from "i18next";
import { beforeAll, describe, expect, it } from "vitest";

import { aProjectVersion } from "../test/jobs";
import {
  preloadVersionChunks,
  renderVersionPage,
  VERSION_API,
  versionReads,
} from "../test/projectVersion";

const when = (iso: string): string =>
  new Intl.DateTimeFormat(i18next.language, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );

/**
 * The page's facts, once the version is read.
 *
 * @returns The list of facts.
 */
async function facts(): Promise<HTMLElement> {
  const term = await screen.findByText("Deployed by", { selector: "dt" });
  return term.closest("dl") as HTMLElement;
}

/**
 * The answer of one fact.
 *
 * @param list - The list of facts.
 * @param term - The fact's term.
 * @returns Its answer.
 */
function fact(list: HTMLElement, term: string): HTMLElement {
  const dt = within(list).getByText(term, { selector: "dt" });
  return dt.nextElementSibling as HTMLElement;
}

beforeAll(preloadVersionChunks);

describe("ProjectVersionPage", () => {
  it("shows the commit, when, who deployed it and where", async () => {
    const version = aProjectVersion();
    renderVersionPage();

    const list = await facts();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("analytics at 4f9d2a7");
    await waitFor(() => {
      expect(document.title).toBe("analytics at 4f9d2a7 · Lakana");
    });
    expect(fact(list, "Repository")).toHaveTextContent("analytics");
    const commit = fact(list, "Commit");
    expect(commit).toHaveTextContent(version.commit_sha);
    expect(commit.querySelector("code")).toHaveTextContent(version.commit_sha);
    expect(fact(list, "Environment")).toHaveTextContent("prod");
    expect(within(fact(list, "Deployed")).getByText(when(version.created_at))).toHaveAttribute(
      "dateTime",
      version.created_at,
    );
    expect(fact(list, "Deployed by")).toHaveTextContent("ana.nowak");

    const trail = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(trail).getByRole("link", { name: "Jobs" })).toHaveAttribute("href", "/jobs");
    expect(within(trail).getByRole("link", { name: "Deploys" })).toHaveAttribute(
      "href",
      "/jobs/deploys?environment=prod&repository=analytics",
    );
    expect(screen.getByRole("heading", { level: 2, name: "1 asset" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "1 check" })).toBeInTheDocument();
  });

  it("says a deleted account deployed it when the name is gone", async () => {
    renderVersionPage({
      [`GET ${VERSION_API}`]: { status: 200, body: aProjectVersion({ deployed_by_name: null }) },
    });

    expect(fact(await facts(), "Deployed by")).toHaveTextContent("an account since deleted");
  });

  it("says a deleted account for an older server that sends no name", async () => {
    const older = aProjectVersion();
    Reflect.deleteProperty(older, "deployed_by_name");
    renderVersionPage({ [`GET ${VERSION_API}`]: { status: 200, body: older } });

    expect(fact(await facts(), "Deployed by")).toHaveTextContent("an account since deleted");
  });

  it("links each package index to its page", async () => {
    renderVersionPage({
      [`GET ${VERSION_API}`]: {
        status: 200,
        body: aProjectVersion({
          manifest: { assets: [], package_indexes: ["team-pypi", "ml models"] },
        }),
      },
    });

    const indexes = fact(await facts(), "Package indexes");
    expect(within(indexes).getByRole("link", { name: "team-pypi" })).toHaveAttribute(
      "href",
      "/settings/package-indexes/team-pypi",
    );
    expect(within(indexes).getByRole("link", { name: "ml models" })).toHaveAttribute(
      "href",
      "/settings/package-indexes/ml%20models",
    );
  });

  it("says None for a version that names no package index", async () => {
    renderVersionPage({
      [`GET ${VERSION_API}`]: { status: 200, body: aProjectVersion({ manifest: {} }) },
    });

    expect(fact(await facts(), "Package indexes")).toHaveTextContent(/^None$/u);
    expect(await screen.findByText("This version builds no assets.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "0 assets" })).toBeInTheDocument();
  });

  it("reads the version once, without SQL", async () => {
    const { server } = renderVersionPage();

    await screen.findByRole("link", { name: /gold\.sales\.fact_sales/u });
    expect(versionReads(server)).toEqual([`${VERSION_API}?sql=false`]);
    expect(server.sent.some((request) => /[?&](asset|check)=/u.test(request.path))).toBe(false);
  });

  it("says so for a version the environment does not have", async () => {
    const { server } = renderVersionPage({
      [`GET ${VERSION_API}`]: {
        status: 404,
        body: { detail: "Project version not found.", type: "NotFoundError" },
      },
    });

    expect(
      await screen.findByText(
        "The environment prod has no such project version. The Deploys tab lists the versions its deploys made.",
      ),
    ).toHaveAttribute("role", "alert");
    expect(screen.getByRole("link", { name: "Back to Deploys" })).toHaveAttribute(
      "href",
      "/jobs/deploys?environment=prod",
    );
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Project version");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(versionReads(server)).toHaveLength(1);
  });

  it("says the environment cannot be read for a refused version", async () => {
    renderVersionPage({
      [`GET ${VERSION_API}`]: {
        status: 403,
        body: { detail: "Missing READ_ENVIRONMENT on prod.", type: "PermissionDenied" },
      },
    });

    expect(
      await screen.findByText(
        "You cannot see this project version: it belongs to the environment prod, which you may not read. Ask an administrator for read access to prod.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to Deploys" })).toBeInTheDocument();
    expect(screen.queryByText(/READ_ENVIRONMENT/u)).toBeNull();
  });

  it("shows the error state with Try again", async () => {
    const { server, user } = renderVersionPage({
      [`GET ${VERSION_API}`]: {
        status: 503,
        body: { detail: "The database is not reachable.", type: "ServiceUnavailable" },
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("The database is not reachable.");
    expect(screen.queryByText("Deployed by")).toBeNull();
    server.route({ [`GET ${VERSION_API}`]: { status: 200, body: aProjectVersion() } });
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await facts()).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(versionReads(server)).toEqual([`${VERSION_API}?sql=false`, `${VERSION_API}?sql=false`]);
  });
});
