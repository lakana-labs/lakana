import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { PackageIndexOut } from "../api";
import { areasFor } from "../shell/areas";
import { aCredential, anIndex } from "../test/packageIndexes";
import { renderShell } from "../test/render";
import { whoami } from "../test/server";

const PATH = "/settings/package-indexes/team";

/** The secret set in dev, there but bound to something else in prod, and missing in test. */
const MIXED = anIndex({
  credential_environments: [
    aCredential({ environment: "dev", state: "set" }),
    aCredential({ environment: "prod", state: "not_bound" }),
    aCredential({ environment: "test", state: "missing" }),
  ],
});

/**
 * Renders the index's page.
 *
 * @param index - The index the server answers.
 * @param secretEnvironments - Where the person manages secrets; null for the administrator's
 *   default (dev and prod).
 * @returns What `renderShell` hands back.
 */
function renderIndex(
  index: PackageIndexOut,
  secretEnvironments: readonly string[] | null = null,
): ReturnType<typeof renderShell> {
  const routes = { "GET /api/v1/package-indexes/team": { status: 200, body: index } };
  if (secretEnvironments === null) return renderShell(PATH, { routes });
  return renderShell(PATH, {
    access: areasFor(false),
    me: { name: "kim", admin: false },
    routes: {
      ...routes,
      "GET /api/v1/whoami": {
        status: 200,
        body: whoami("kim", false, true, false, secretEnvironments, false, {
          readsEnvironments: true,
        }),
      },
    },
  });
}

/**
 * The credential panel, once the page is read.
 *
 * @returns The panel.
 */
const panel = (): Promise<HTMLElement> =>
  screen.findByRole("region", { name: "Credential in each environment" });

/**
 * The environment and state of each row.
 *
 * @param scope - The panel.
 * @returns The rows' texts.
 */
const states = (scope: HTMLElement): (string | null)[][] =>
  within(scope)
    .getAllByRole("row")
    .slice(1)
    .map((row) => [...(row as HTMLTableRowElement).cells].map((cell) => cell.textContent));

describe("PackageIndexCredentials", () => {
  it("says per environment whether the secret is set, as glyph and word", async () => {
    renderIndex(MIXED);

    const credentials = await panel();
    expect(within(credentials).getByText(/from the secret team-index/)).toBeInTheDocument();
    expect(states(credentials)).toEqual([
      ["Environment dev", "Set"],
      ["Environment prod", "Set, but not bound to this index"],
      ["Environment test", "Not set"],
    ]);
    const table = within(credentials).getByRole("table");
    expect(table).toHaveClass("list", "list-static");
    expect(within(table).queryByRole("link")).not.toBeInTheDocument();
    const pills = [...table.querySelectorAll(".status-label")];
    expect(pills.map((pill) => pill.className)).toEqual([
      "status-label pill pill-ok",
      "status-label pill pill-warn",
      "status-label pill pill-neutral",
    ]);
    expect(pills.every((pill) => pill.querySelector("svg") !== null)).toBe(true);
  });

  it("scrolls the states in their own region, so a narrow window does not scroll the page", async () => {
    renderIndex(MIXED);

    const credentials = await panel();
    const region = within(credentials).getByRole("region", {
      name: "Where the secret is set",
    });
    expect(region).toHaveClass("list-scroll");
    expect(region).toHaveAttribute("tabindex", "0");
    expect(within(region).getByRole("table")).toBeInTheDocument();
  });

  it("says what to do where it is not set, and links to Secrets for someone who manages them", async () => {
    renderIndex(MIXED);

    const credentials = await panel();
    expect(
      within(credentials).getByText(/not bound to this index, someone who manages secrets/),
    ).toHaveTextContent(/a build there that needs this index fails/);
    expect(within(credentials).getByRole("link", { name: "Open Secrets" })).toHaveAttribute(
      "href",
      "/settings/access/secrets?environment=prod",
    );
    // Drawn in the accent by its paragraph's class, never the browser's own link blue.
    expect(
      within(credentials).getByRole("link", { name: "Open Secrets" }).parentElement,
    ).toHaveClass("package-index-secrets");
  });

  it("says nothing to do where it is set everywhere", async () => {
    renderIndex(anIndex());

    const credentials = await panel();
    expect(states(credentials)).toEqual([["Environment dev", "Set"]]);
    expect(within(credentials).queryByText(/a build there that needs/)).not.toBeInTheDocument();
    expect(within(credentials).queryByRole("link")).not.toBeInTheDocument();
  });

  it("leaves the link out for someone who manages no secret", async () => {
    renderIndex(MIXED, []);

    const credentials = await panel();
    expect(
      within(credentials).getByText(/a build there that needs this index fails/),
    ).toBeVisible();
    expect(within(credentials).queryByRole("link")).not.toBeInTheDocument();
  });

  it("leaves the link out when the person manages secrets only where it is set", async () => {
    renderIndex(MIXED, ["dev"]);

    const credentials = await panel();
    expect(
      within(credentials).getByText(/a build there that needs this index fails/),
    ).toBeVisible();
    expect(within(credentials).queryByRole("link")).not.toBeInTheDocument();
  });

  it("marks a hidden character in the secret's name in every sentence", async () => {
    renderIndex({ ...MIXED, credential_secret: "team\u202e-index\u3164" });

    const credentials = await panel();
    expect(
      within(credentials).getByText(/from the secret teamU\+202E-indexU\+3164 in each/),
    ).toBeInTheDocument();
    expect(
      within(credentials).getByText(/creates the secret teamU\+202E-indexU\+3164 bound/),
    ).toBeInTheDocument();
    expect(credentials.textContent).not.toMatch(/[\u202e\u3164]/);
  });

  it("says the page cannot tell when the person reads no environment", async () => {
    renderIndex(anIndex({ credential_environments: [] }));

    const credentials = await panel();
    expect(
      within(credentials).getByText(
        "This page cannot say where the secret is set: you read no environment.",
      ),
    ).toBeInTheDocument();
    expect(within(credentials).queryByRole("table")).not.toBeInTheDocument();
  });

  it("says the same for an older server without the states", async () => {
    const { credential_environments: states, ...older } = anIndex();
    expect(states).toHaveLength(1);
    renderIndex(older);

    const credentials = await panel();
    expect(
      within(credentials).getByText(
        "This page cannot say where the secret is set: the server does not say.",
      ),
    ).toBeInTheDocument();
    expect(within(credentials).queryByRole("table")).not.toBeInTheDocument();
  });

  it("never shows a secret's value", async () => {
    renderIndex(MIXED);

    const credentials = await panel();
    expect(credentials.textContent).toBe(
      [
        "Credential in each environment",
        "Builds read the credential from the secret team-index in each environment.",
        "“Set” means a secret of that name there is bound to this index; it does not check the password.",
        "EnvironmentState",
        "Environment devSet",
        "Environment prodSet, but not bound to this index",
        "Environment testNot set",
        "Where it is not set, or not bound to this index, someone who manages secrets in that environment creates the secret team-index bound to this index, or binds the one that exists. Until then, a build there that needs this index fails.",
        "Open Secrets",
      ].join(""),
    );
  });
});
