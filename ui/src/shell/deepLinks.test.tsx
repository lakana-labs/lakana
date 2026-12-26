import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { screen, waitFor } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";

import { tablePath } from "../catalog/paths";
import { jobRunPath } from "../jobs/paths";
import { versionPath } from "../models/paths";
import { runPath } from "../queries/paths";
import { artifactRoutes } from "../test/artifacts";
import { aJobRun, preloadJobsScreen } from "../test/jobs";
import { aVersion, modelRoutes } from "../test/models";
import { queryRoutes } from "../test/queries";
import { renderShell } from "../test/render";
import type { FakeRoute } from "../test/server";
import { table, VIEW } from "../test/table";

const page = readFileSync(
  resolve(import.meta.dirname, "../../../docs/site/reference/deep-links.md"),
  "utf8",
);

/** What the page promises, by what an address opens: the rows of its table of addresses. */
const PROMISED = new Map(
  [...page.matchAll(/^\| (?<opens>[^|]+) \| `(?<address>\/[^`]*)` \|$/gmu)].map((row) => [
    row.groups?.opens ?? "",
    row.groups?.address ?? "",
  ]),
);

/** Parts of an address that need encoding, so a parameter that is not one part would show. */
const NAMES = { environment: "prod", namespace: "gold.sales eu", id: "7c0e/1" };

/** One promised address: its parameters, the interface's own address and what the screen reads. */
interface Promised {
  /** The name of what it opens, as the page gives it. */
  readonly opens: string;
  /** A value for each parameter of the address. */
  readonly values: Readonly<Record<string, string>>;
  /** The address the interface itself makes for the same thing. */
  readonly own: string;
  /** The read of the server by which the right screen shows itself. */
  readonly reads: string;
  /** What the server answers, beside the shell's own routes. */
  readonly routes?: Record<string, FakeRoute>;
}

const { environment, namespace, id } = NAMES;
const inNamespace = `/api/v1/environments/prod/namespaces/${namespace}`;

const LINKS: readonly Promised[] = [
  {
    opens: "A table",
    values: { environment, namespace, table: "fact sales" },
    own: tablePath(environment, namespace, "fact sales"),
    reads: `${inNamespace}/tables/fact sales`,
  },
  {
    opens: "A run",
    values: { environment, run_id: id },
    own: jobRunPath(environment, id),
    reads: `/api/v1/environments/prod/runs/${id}`,
    routes: { [`GET /api/v1/environments/prod/runs/${id}`]: { status: 200, body: aJobRun() } },
  },
  {
    opens: "A query",
    values: { environment, query_id: id },
    own: runPath(environment, id),
    reads: `/api/v1/environments/prod/queries/${id}`,
    routes: queryRoutes(),
  },
  ...(["3", "current"] as const).map((version) => ({
    opens: "A model version",
    values: { environment, namespace, model: "churn model", version },
    own: versionPath(
      { environment, namespace, name: "churn model" },
      version === "current" ? version : Number(version),
    ),
    reads: `${inNamespace}/models/churn model/versions/${version}`,
    routes: modelRoutes({
      [`GET ${inNamespace}/models/churn model/versions/${version}`]: {
        status: 200,
        body: aVersion(3),
      },
    }),
  })),
];

/**
 * Writes the values into an address of the page, each percent-encoded as the page says.
 *
 * @param address - The address with its parameters in braces.
 * @param values - A value for each parameter.
 * @returns The address to open.
 */
function filled(address: string, values: Readonly<Record<string, string>>): string {
  return address.replace(/\{(?<name>\w+)\}/gu, (whole, name: string) =>
    values[name] === undefined ? whole : encodeURIComponent(values[name]),
  );
}

describe("the deep links the documentation promises", () => {
  // The first load of an area's chunk takes longer than a `findBy` waits under coverage.
  beforeAll(async () => {
    await Promise.all([
      preloadJobsScreen(),
      import("../catalog/CatalogScreen"),
      import("../queries/QueriesScreen"),
      import("../models/ModelsScreen"),
    ]);
  });

  it("are four, each opened by a test below", () => {
    expect(PROMISED.size).toBe(4);
    expect(new Set(LINKS.map((link) => link.opens))).toEqual(new Set(PROMISED.keys()));
  });

  it("explain every parameter they have", () => {
    const used = [...PROMISED.values()].flatMap((address) =>
      [...address.matchAll(/\{(?<name>\w+)\}/gu)].map((match) => match.groups?.name ?? ""),
    );
    const explained = [...page.matchAll(/^\| `(?<name>\w+)` \|/gmu)].map(
      (match) => match.groups?.name ?? "",
    );

    expect(new Set(explained)).toEqual(new Set(used));
  });

  it.each(LINKS)("$opens opens at $own", async ({ opens, values, own, reads, routes }) => {
    const address = filled(PROMISED.get(opens) ?? "", values);
    expect(address).toBe(own);

    const { server } = renderShell(address, { routes: routes ?? {} });

    await waitFor(() => {
      expect(server.sent.map((sent) => decodeURIComponent(sent.path))).toContain(reads);
    });
    expect(screen.queryByRole("heading", { name: "This page does not exist" })).toBeNull();
  });

  it.each([
    { kind: "VIEW", word: "View" },
    { kind: "EXTERNAL", word: "External" },
    { kind: "ARTIFACT", word: "Artifact" },
  ] as const)("a table's address opens a thing of the kind $kind too", async ({ kind, word }) => {
    const address = filled(PROMISED.get("A table") ?? "", {
      environment,
      namespace: "ml",
      table: "model",
    });
    const base = kind === "VIEW" ? VIEW : table();
    // Without a model kind of its own, which would stand in place of the kind.
    const thing = { ...base, namespace: "ml", name: "model", kind, model: null };

    renderShell(address, {
      routes: {
        ...artifactRoutes(),
        "GET /api/v1/environments/prod/namespaces/ml/tables/model": { status: 200, body: thing },
      },
    });

    // The heading stands while the page loads; the kind comes with what the server answered.
    expect(await screen.findByText(new RegExp(`^${word}\\b`, "u"))).toBeVisible();
    expect(screen.getByRole("heading", { level: 1, name: "model" })).toBeVisible();
  });
});
