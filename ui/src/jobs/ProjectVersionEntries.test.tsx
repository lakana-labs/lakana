import { screen, within } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";

import type { ProjectVersionOut } from "../api/projectVersions";
import { aProjectVersion, aVersionAsset, aVersionCheck } from "../test/jobs";
import { preloadVersionChunks, renderVersionPage, VERSION_API } from "../test/projectVersion";

/**
 * Renders the page over a version with this manifest.
 *
 * @param manifest - The version's manifest.
 * @returns The fake server and a user-event session.
 */
function renderManifest(manifest: ProjectVersionOut["manifest"]) {
  return renderVersionPage({
    [`GET ${VERSION_API}`]: { status: 200, body: aProjectVersion({ manifest }) },
  });
}

/**
 * One list of the page, once it is drawn.
 *
 * @param name - The list's region's name.
 * @returns The list's table.
 */
async function list(name: string): Promise<HTMLElement> {
  const region = await screen.findByRole("region", { name });
  return within(region).getByRole("table");
}

/**
 * A list's body rows, the head left out.
 *
 * @param table - The list.
 * @returns The rows.
 */
function rows(table: HTMLElement): [HTMLElement, ...HTMLElement[]] {
  const [first, ...more] = within(table).getAllByRole("row").slice(1);
  if (first === undefined) {
    throw new Error("The list has no rows.");
  }
  return [first, ...more];
}

/** The server's sentences for each reason, as it words them. */
const RESTRICTED =
  "The file is shown only to people who may read this environment and every table the file uses, without a row filter or column mask. Open it in your git host if you have access there, or ask an administrator.";
const NOT_RECORDED =
  "Lakana has not recorded this file for the deployed version: it was deployed before Lakana kept project files, or its code no longer matches what this release records. Deploy a new commit to record the file.";
const NOT_SCANNED =
  "Lakana has not yet checked this file for credentials, so it is not shown: the version was deployed before Lakana checked files, and a worker checks it in the background. Try again later, or deploy a new commit.";
const SCAN_INCOMPLETE =
  "Lakana's check of this version for credentials ran out of time before it reached this file, so it is not shown. Deploy the same commit again to check the version in full.";

beforeAll(preloadVersionChunks);

describe("ProjectVersionEntries", () => {
  it("lists the assets and checks, each that can be shown opening its SQL", async () => {
    renderManifest({
      assets: [
        aVersionAsset(),
        aVersionAsset({
          table: "silver.stores.dim_store",
          path: "assets/silver/dim_store.sql",
          materialize: "view",
          metadata: { owner: { team: "retail" } },
        }),
      ],
      checks: [aVersionCheck(), aVersionCheck({ name: "store_known", on_failure: "warn" })],
    });

    const assets = await list("Assets of this version");
    expect(assets).toHaveClass("list");
    expect(assets).not.toHaveClass("list-static");
    const [sales, store] = rows(assets);
    const link = within(sales).getByRole("link", { name: /^gold\.sales\.fact_sales/u });
    expect(link).toHaveClass("row-name");
    expect(link).toHaveAttribute(
      "href",
      "/jobs/prod/versions/1b2c3d4e-5f60-4718-9a2b-3c4d5e6f7081?asset=gold.sales.fact_sales",
    );
    expect(sales).toHaveTextContent("table");
    expect(sales).toHaveTextContent("sales-analytics");
    expect(sales).toHaveTextContent("Shown");
    expect(within(sales).getByText("›")).toHaveAttribute("aria-hidden", "true");
    // An owner that is not a name is not known: the dash, and the words for a screen reader.
    expect(store).toHaveTextContent("No owner");
    expect(store).not.toHaveTextContent("retail");
    expect(store).toHaveTextContent("view");

    const checks = await list("Checks of this version");
    const [positive, known] = rows(checks);
    expect(within(positive).getByRole("link", { name: /^amount_positive/u })).toHaveAttribute(
      "href",
      "/jobs/prod/versions/1b2c3d4e-5f60-4718-9a2b-3c4d5e6f7081?check=amount_positive",
    );
    expect(positive).toHaveTextContent("gold.sales.fact_sales");
    expect(positive).toHaveTextContent("Blocks publication");
    expect(known).toHaveTextContent("Warns");
    expect(screen.queryByRole("heading", { name: "Why some SQL is not shown" })).toBeNull();
  });

  it("says in words why a source is not shown, and gives no link", async () => {
    renderManifest({
      assets: [
        aVersionAsset({
          table: "gold.hr.salaries",
          content_reason: "restricted",
          content_message: RESTRICTED,
        }),
        aVersionAsset({
          table: "gold.sales.legacy_orders",
          content_reason: "not_recorded",
          content_message: NOT_RECORDED,
        }),
        aVersionAsset({
          table: "gold.sales.refunds",
          content_reason: "not_scanned",
          content_message: NOT_SCANNED,
        }),
        aVersionAsset({
          table: "gold.sales.returns",
          content_reason: "scan_incomplete",
          content_message: SCAN_INCOMPLETE,
        }),
        aVersionAsset({
          table: "gold.hr.headcount",
          hidden_references: 2,
          content_reason: "restricted",
          content_message: RESTRICTED,
        }),
      ],
      checks: [
        aVersionCheck({
          name: "salary_band",
          hidden_references: 1,
          content_reason: "restricted",
          content_message: RESTRICTED,
        }),
      ],
    });

    const assets = await list("Assets of this version");
    expect(within(assets).queryAllByRole("link")).toEqual([]);
    expect(assets).not.toHaveTextContent("›");
    const [restricted, notRecorded, notScanned, incomplete, references] = rows(assets);
    expect(restricted).toHaveTextContent(
      "Not shown: you may not read every table it uses, or one has a row filter or column mask",
    );
    expect(notRecorded).toHaveTextContent(
      "Not shown: Lakana did not record this file for the version",
    );
    expect(notScanned).toHaveTextContent(
      "Not shown: Lakana has not checked this file for credentials yet",
    );
    expect(incomplete).toHaveTextContent(
      "Not shown: Lakana's check for credentials did not reach this file",
    );
    expect(references).toHaveTextContent("Not shown: it reads 2 tables you may not read");
    expect(within(restricted).getByText("gold.hr.salaries")).toHaveClass("row-name");
    expect(within(restricted).getByText("gold.hr.salaries").tagName).toBe("SPAN");
    // The server's sentences say what to do, once each, under the lists; never in a cell.
    expect(restricted).not.toHaveTextContent(RESTRICTED);

    const checks = await list("Checks of this version");
    expect(within(checks).queryAllByRole("link")).toEqual([]);
    expect(rows(checks)[0]).toHaveTextContent("Not shown: it reads 1 table you may not read");

    const why = screen.getByRole("heading", { name: "Why some SQL is not shown" });
    const notes = why.closest("section") as HTMLElement;
    for (const sentence of [RESTRICTED, NOT_RECORDED, NOT_SCANNED, SCAN_INCOMPLETE]) {
      expect(within(notes).getAllByText(sentence)).toHaveLength(1);
    }
  });

  it("says how many values are hidden in a source that is shown", async () => {
    renderManifest({
      assets: [
        aVersionAsset({ hidden_credentials: 1, credential_message: "1 value is shown as ••••." }),
        aVersionAsset({ table: "gold.sales.dim_date", hidden_credentials: 3 }),
      ],
    });

    const [one, three] = rows(await list("Assets of this version"));
    expect(one).toHaveTextContent("Shown, 1 value that looks like a credential hidden");
    expect(three).toHaveTextContent("Shown, 3 values that look like credentials hidden");
    expect(within(one).getByRole("link", { name: /^gold\.sales\.fact_sales/u })).toBeVisible();
  });

  it("names a reason a newer server sends with its message", async () => {
    renderManifest({
      assets: [
        aVersionAsset({
          content_reason: "too_large",
          content_message: "The file is larger than 1 MiB, so it is not shown here.‮",
        }),
      ],
    });

    const [row] = rows(await list("Assets of this version"));
    expect(row).toHaveTextContent("The file is larger than 1 MiB, so it is not shown here.U+202E");
    expect(within(row).queryByRole("link")).toBeNull();
  });

  it("names a table appended to before the upgrade in the words of today", async () => {
    const older = aVersionAsset({ table: "gold.older", materialize: "incremental" });
    Reflect.deleteProperty(older, "write");
    renderManifest({
      assets: [
        aVersionAsset({ table: "gold.log", materialize: "incremental", write: "append" }),
        older,
      ],
    });

    const words = rows(await list("Assets of this version")).map((row) =>
      within(row)
        .getAllByRole("cell")
        .slice(1, 3)
        .map((cell) => cell.textContent),
    );
    expect(words).toEqual([
      ["table", "append"],
      ["table", "append"],
    ]);
  });

  it("says how a run writes each table, and nothing for what is no table", async () => {
    const unsaid = aVersionAsset({ table: "gold.unsaid" });
    Reflect.deleteProperty(unsaid, "write");
    renderManifest({
      assets: [
        aVersionAsset({ table: "gold.merged", write: "merge" }),
        aVersionAsset({ table: "gold.newer", write: "upsert_\u202Eall" }),
        unsaid,
        aVersionAsset({ table: "gold.seen", materialize: "view", write: "replace" }),
        aVersionAsset({ table: "gold.churn", output: "model", write: "replace" }),
      ],
    });

    const assets = await list("Assets of this version");
    expect(within(assets).getByRole("columnheader", { name: "Write mode" })).toBeInTheDocument();
    const modes = rows(assets).map((row) => within(row).getAllByRole("cell")[2]?.textContent);
    const none = expect.stringContaining("No write mode: no run writes a table for it") as string;
    expect(modes).toEqual([
      "merge",
      "upsert_U+202Eall",
      expect.stringContaining("Not set"),
      none,
      none,
    ]);
  });

  it("writes a missing materialization, and a newer reason without a sentence by its code", async () => {
    const bare = aVersionAsset({ content_reason: "quarantined", content_message: null });
    Reflect.deleteProperty(bare, "materialize");
    renderManifest({ assets: [bare] });

    const [row] = rows(await list("Assets of this version"));
    expect(row).toHaveTextContent("Not set");
    expect(row).toHaveTextContent(
      "Not shown, for a reason this version of Lakana does not know (quarantined)",
    );
    expect(screen.queryByRole("heading", { name: "Why some SQL is not shown" })).toBeNull();
  });

  it("opens only the first of two checks of the same name, and says so of the second", async () => {
    renderManifest({
      assets: [aVersionAsset()],
      checks: [
        aVersionCheck({ name: "fresh", table: "gold.sales.fact_sales" }),
        aVersionCheck({ name: "fresh", table: "silver.stores.dim_store" }),
        aVersionCheck({ name: "Fresh", table: "silver.stores.dim_store" }),
      ],
    });

    const [first, second, other] = rows(await list("Checks of this version")) as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
    expect(within(first).getByRole("link", { name: /^fresh/u })).toBeInTheDocument();
    expect(within(second).queryByRole("link")).toBeNull();
    expect(second).toHaveTextContent(
      "Not shown on its own: an earlier check has the same name, and its name opens that one",
    );
    // The server matches a name exactly, so a name in other case is a check of its own.
    expect(within(other).getByRole("link", { name: /^Fresh/u })).toBeInTheDocument();
  });

  it("shows no Checks for a version without checks", async () => {
    renderManifest({ assets: [aVersionAsset()] });

    await list("Assets of this version");
    expect(screen.queryByRole("heading", { name: /checks?$/u })).toBeNull();
    expect(screen.queryByRole("region", { name: "Checks of this version" })).toBeNull();
  });

  it("writes a check's missing failure and an unknown one as the server sends it", async () => {
    const without = aVersionCheck({ name: "plain" });
    Reflect.deleteProperty(without, "on_failure");
    renderManifest({
      assets: [],
      checks: [without, aVersionCheck({ name: "newer", on_failure: "quarantine" })],
    });

    const [plain, newer] = rows(await list("Checks of this version"));
    expect(plain).toHaveTextContent("Not set");
    expect(newer).toHaveTextContent("quarantine");
  });
});
