import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { freshSession, STALE_SESSION, STEP_UP_ROUTES } from "../test/access";
import { anIndex } from "../test/packageIndexes";
import { renderShell } from "../test/render";
import { BUSY_ANSWER, BUSY_WORDS, type FakeRoute, type FakeServer, whoami } from "../test/server";
import { fakeWebAuthn } from "../test/webauthn";

const LIST = "/settings/package-indexes";
const PAGE = "/settings/package-indexes/team";

/** The team's index, with its password in `team-index`, as the server answers it once added. */
const TEAM = anIndex();

/** An open index that asks for no credential. */
const OPEN = anIndex({
  id: "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
  name: "open-wheels",
  url: "https://wheels.example.com/simple",
  credential_secret: null,
  credential_environments: [],
});

/**
 * Renders Settings for an administrator who also manages package indexes.
 *
 * @param path - Where to start.
 * @param routes - More routes.
 * @returns The rendered shell.
 */
function renderAsManager(
  path: string,
  routes: Record<string, FakeRoute>,
): ReturnType<typeof renderShell> {
  return renderShell(path, {
    routes: {
      "GET /api/v1/whoami": {
        status: 200,
        body: whoami("admin", true, true, true, ["dev", "prod"], true, {
          instanceActions: ["MANAGE_ENVIRONMENT", "MANAGE_REPOSITORY", "MANAGE_PACKAGE_INDEX"],
        }),
      },
      "GET /api/v1/sign-in/session": freshSession(),
      "GET /api/v1/package-indexes": { status: 200, body: [] },
      "GET /api/v1/package-indexes/team": { status: 200, body: TEAM },
      ...routes,
    },
  });
}

/**
 * The writes the fake server saw, as `METHOD path`.
 *
 * @param server - The fake server.
 * @returns The writes.
 */
function writes(server: FakeServer): string[] {
  return server.sent
    .filter((request) => request.method !== "GET" && !request.path.includes("/sign-in/"))
    .map((request) => `${request.method} ${request.path}`);
}

/**
 * Opens Add index on the list and fills in the fields given.
 *
 * @param user - The user.
 * @param fields - What to type into each field.
 * @param fields.name - The name.
 * @param fields.url - The URL.
 * @param fields.secret - The credential secret's name.
 * @returns The dialog.
 */
async function openAdd(
  user: ReturnType<typeof renderShell>["user"],
  fields: { readonly name?: string; readonly url?: string; readonly secret?: string },
): Promise<HTMLElement> {
  await user.click(await screen.findByRole("button", { name: "Add index" }));
  const dialog = await screen.findByRole("dialog", { name: "Add a package index" });
  if (fields.name !== undefined) {
    await user.type(within(dialog).getByRole("textbox", { name: "Name" }), fields.name);
  }
  if (fields.url !== undefined) {
    await user.type(within(dialog).getByRole("textbox", { name: "URL" }), fields.url);
  }
  if (fields.secret !== undefined) {
    await user.type(
      within(dialog).getByRole("textbox", { name: /Credential secret/ }),
      fields.secret,
    );
  }
  return dialog;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("PackageIndexDialogs", () => {
  it("adds an index and opens its page", async () => {
    fakeWebAuthn();
    const { server, user } = renderAsManager(LIST, {
      "GET /api/v1/sign-in/session": STALE_SESSION,
      ...STEP_UP_ROUTES,
      "POST /api/v1/package-indexes": { status: 201, body: TEAM },
    });
    const dialog = await openAdd(user, {
      name: "team",
      url: "https://pkgs.example.org/simple",
      secret: "team-index",
    });
    expect(within(dialog).getByText(/without a user name or password/)).toBeInTheDocument();
    expect(within(dialog).getByText(/one per environment/)).toBeInTheDocument();
    expect(within(dialog).queryByLabelText(/password/i)).not.toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    expect(await screen.findByRole("heading", { level: 1, name: "team" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    const touchFirst = server.sent
      .map((request) => `${request.method} ${request.path}`)
      .filter((call) => call.startsWith("POST"));
    expect(touchFirst).toEqual([
      "POST /api/v1/sign-in/step-up/options",
      "POST /api/v1/sign-in/step-up",
      "POST /api/v1/package-indexes",
    ]);
    expect(
      server.sent.find(
        (request) => request.method === "POST" && request.path === "/api/v1/package-indexes",
      )?.body,
    ).toStrictEqual({
      name: "team",
      url: "https://pkgs.example.org/simple",
      credential_secret: "team-index",
    });
    expect(
      await screen.findByRole("region", { name: "Credential in each environment" }),
    ).toBeInTheDocument();
  });

  it("adds one without a secret", async () => {
    const { server, user } = renderAsManager(LIST, {
      "POST /api/v1/package-indexes": { status: 201, body: OPEN },
      "GET /api/v1/package-indexes/open-wheels": { status: 200, body: OPEN },
    });
    const dialog = await openAdd(user, {
      name: " open-wheels ",
      url: "https://wheels.example.com/simple",
    });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    expect(
      await screen.findByRole("heading", { level: 1, name: "open-wheels" }),
    ).toBeInTheDocument();
    expect(
      server.sent.find(
        (request) => request.method === "POST" && request.path === "/api/v1/package-indexes",
      )?.body,
    ).toStrictEqual({ name: "open-wheels", url: "https://wheels.example.com/simple" });
  });

  it("asks for name and URL before sending", async () => {
    const { server, user } = renderAsManager(LIST, {});
    const dialog = await openAdd(user, {});

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    expect(within(dialog).getByText("Enter the index's name.")).toBeInTheDocument();
    expect(within(dialog).getByText("Enter the index's URL.")).toBeInTheDocument();
    expect(within(dialog).getByRole("textbox", { name: "Name" })).toHaveFocus();
    expect(writes(server)).toEqual([]);
    expect(server.sent.some((request) => request.path === "/api/v1/sign-in/session")).toBe(false);
  });

  it("shows the server's refusal of a taken name and keeps the dialog open", async () => {
    const { server, user } = renderAsManager(LIST, {
      "POST /api/v1/package-indexes": {
        status: 409,
        body: {
          detail: "A package index named 'team' already exists.",
          code: "already_exists",
          field: "name",
        },
      },
    });
    const dialog = await openAdd(user, { name: "team", url: "https://pkgs.example.org/simple" });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    const refusal = await within(dialog).findByRole("alert");
    expect(refusal).toHaveTextContent("A package index named 'team' already exists.");
    const name = within(dialog).getByRole("textbox", { name: "Name" });
    expect(name).toHaveAttribute("aria-invalid", "true");
    expect(name.getAttribute("aria-describedby")).toContain(refusal.closest("[id]")?.id);
    expect(name).toHaveValue("team");
    expect(writes(server)).toEqual(["POST /api/v1/package-indexes"]);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("shows the server's refusal of a URL with a user name beside the URL", async () => {
    const { user } = renderAsManager(LIST, {
      "POST /api/v1/package-indexes": {
        status: 422,
        body: {
          detail:
            "The package index URL must not contain a user name or a password. Store them in a secret and name it with --credential-secret.",
          code: "invalid",
          field: "url",
        },
      },
    });
    const dialog = await openAdd(user, {
      name: "team",
      url: "https://kim@pkgs.example.org/simple",
    });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    const refusal = await within(dialog).findByRole("alert");
    expect(refusal).toHaveTextContent("must not contain a user name or a password");
    const url = within(dialog).getByRole("textbox", { name: "URL" });
    expect(url).toHaveAttribute("aria-invalid", "true");
    expect(within(dialog).getByRole("textbox", { name: "Name" })).not.toHaveAttribute(
      "aria-invalid",
    );
  });

  it.each([
    ["Name", "name", "Package index name must not contain a '.'."],
    [
      "Credential secret (optional)",
      "credential_secret",
      "credential_secret must be a secret name with no spaces.",
    ],
  ])(
    "puts the server's refusal beside %s, and forgets it once the field changes",
    async (label, field, detail) => {
      const { user } = renderAsManager(LIST, {
        "POST /api/v1/package-indexes": {
          status: 422,
          body: { detail, code: "invalid", field },
        },
      });
      const dialog = await openAdd(user, {
        name: "te.am",
        url: "https://pkgs.example.org/simple",
        secret: "team index",
      });

      await user.click(within(dialog).getByRole("button", { name: "Add index" }));

      expect(await within(dialog).findByRole("alert")).toHaveTextContent(detail);
      const textbox = within(dialog).getByRole("textbox", { name: label });
      expect(textbox).toHaveAttribute("aria-invalid", "true");
      await user.type(within(dialog).getByRole("textbox", { name: "URL" }), "/");
      expect(textbox).toHaveAttribute("aria-invalid", "true");
      await user.type(textbox, "x");
      expect(textbox).not.toHaveAttribute("aria-invalid");
      expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();
    },
  );

  it("puts a refusal of the whole step under the buttons, beside no field", async () => {
    const { user } = renderAsManager(LIST, {
      "POST /api/v1/package-indexes": {
        status: 422,
        body: {
          detail: "The request is not valid: body.url: Field required.",
          code: "invalid_request",
          problems: [{ field: "body.url", message: "Field required" }],
        },
      },
    });
    const dialog = await openAdd(user, { name: "team", url: "https://pkgs.example.org/simple" });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Field required");
    for (const textbox of within(dialog).getAllByRole("textbox")) {
      expect(textbox).not.toHaveAttribute("aria-invalid");
    }
  });

  it("asks for the URL when only the name is given", async () => {
    const { server, user } = renderAsManager(LIST, {});
    const dialog = await openAdd(user, { name: "team" });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    expect(within(dialog).queryByText("Enter the index's name.")).not.toBeInTheDocument();
    expect(within(dialog).getByText("Enter the index's URL.")).toBeInTheDocument();
    expect(within(dialog).getByRole("textbox", { name: "URL" })).toHaveFocus();
    expect(writes(server)).toEqual([]);
  });

  it("shows the server's sentence when it will not bind the secret", async () => {
    const detail =
      "Secret 'team​-index' of environment 'dev' is not bound to the package index 'team'. Register the index without a credential first, then ask someone who may manage secrets in 'dev' to bind it to the index: lakana secret bind team-index --env dev --package-index team";
    const { user } = renderAsManager(LIST, {
      "POST /api/v1/package-indexes": {
        status: 403,
        body: {
          detail,
          code: "secret_binding_refused",
          reason: "secret_not_bound_to_entry",
          field: "credential_secret",
        },
      },
    });
    const dialog = await openAdd(user, {
      name: "team",
      url: "https://pkgs.example.org/simple",
      secret: "team-index",
    });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    const refusal = await within(dialog).findByRole("alert");
    expect(refusal).toHaveTextContent(detail.replace("​", "U+200B"), {
      normalizeWhitespace: false,
    });
    expect(within(dialog).getByRole("textbox", { name: /Credential secret/ })).toHaveAttribute(
      "aria-invalid",
      "true",
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("sends nothing when the touch is cancelled", async () => {
    const webauthn = fakeWebAuthn();
    webauthn.get.mockRejectedValue(new DOMException("Cancelled.", "NotAllowedError"));
    const { server, user } = renderAsManager(LIST, {
      "GET /api/v1/sign-in/session": STALE_SESSION,
      ...STEP_UP_ROUTES,
    });
    const dialog = await openAdd(user, { name: "team", url: "https://pkgs.example.org/simple" });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    expect(await within(dialog).findByRole("alert")).toBeVisible();
    await waitFor(() => {
      expect(webauthn.get).toHaveBeenCalled();
    });
    expect(writes(server)).toEqual([]);
    expect(within(dialog).getByRole("textbox", { name: "Name" })).toHaveValue("team");
  });

  it("shows the error state with Try again when the server cannot be reached", async () => {
    const { server, user } = renderAsManager(LIST, {
      "POST /api/v1/package-indexes": {
        status: 503,
        body: {
          detail: "The audit log cannot be written right now.",
          code: "audit_unavailable",
        },
      },
    });
    const dialog = await openAdd(user, { name: "team", url: "https://pkgs.example.org/simple" });

    await user.click(within(dialog).getByRole("button", { name: "Add index" }));

    const retry = await within(dialog).findByRole("button", { name: "Try again" });
    expect(within(dialog).getByRole("alert")).toHaveTextContent(/nothing was changed/);
    expect(within(dialog).getByRole("alert")).not.toHaveTextContent("audit log");
    expect(within(dialog).getByRole("textbox", { name: "Name" })).not.toHaveAttribute(
      "aria-invalid",
    );
    server.route({ "POST /api/v1/package-indexes": { status: 201, body: TEAM } });
    await user.click(retry);

    expect(await screen.findByRole("heading", { level: 1, name: "team" })).toBeInTheDocument();
    expect(writes(server)).toEqual([
      "POST /api/v1/package-indexes",
      "POST /api/v1/package-indexes",
    ]);
  });

  it.each([
    ["adding", "POST /api/v1/package-indexes"],
    ["removing", "DELETE /api/v1/package-indexes/team"],
  ])("says the server is busy when it does not start %s", async (step, route) => {
    const { user } = renderAsManager(step === "adding" ? LIST : PAGE, { [route]: BUSY_ANSWER });
    let dialog: HTMLElement;
    if (step === "adding") {
      dialog = await openAdd(user, { name: "team", url: "https://pkgs.example.org/simple" });
    } else {
      await user.click(await screen.findByRole("button", { name: "Remove package index team" }));
      dialog = await screen.findByRole("dialog", { name: "Remove team?" });
      await user.type(
        within(dialog).getByRole("textbox", { name: "Type team to remove it" }),
        "team",
      );
    }

    await user.click(
      within(dialog).getByRole("button", {
        name: step === "adding" ? "Add index" : "Remove index",
      }),
    );

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(BUSY_WORDS);
    expect(within(dialog).getByRole("button", { name: "Try again" })).toBeVisible();
  });

  it("changes the URL only", async () => {
    const moved = { ...TEAM, url: "https://pkgs.example.org/team/simple" };
    const { server, user } = renderAsManager(PAGE, {
      "PATCH /api/v1/package-indexes/team": { status: 200, body: moved },
    });
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    const url = within(dialog).getByRole("textbox", { name: "URL" });
    expect(url).toHaveValue("https://pkgs.example.org/simple");
    expect(within(dialog).getByRole("textbox", { name: /Credential secret/ })).toHaveValue(
      "team-index",
    );
    server.route({ "GET /api/v1/package-indexes/team": { status: 200, body: moved } });
    await user.clear(url);
    await user.type(url, "https://pkgs.example.org/team/simple");

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(server.sent.find((request) => request.method === "PATCH")?.body).toStrictEqual({
      url: "https://pkgs.example.org/team/simple",
    });
    expect(await screen.findByText("https://pkgs.example.org/team/simple")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Edit package index team" })).toHaveFocus();
    });
  });

  it("clears the secret", async () => {
    const { server, user } = renderAsManager(PAGE, {
      "PATCH /api/v1/package-indexes/team": {
        status: 200,
        body: { ...TEAM, credential_secret: null, credential_environments: [] },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    await user.clear(within(dialog).getByRole("textbox", { name: /Credential secret/ }));

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(server.sent.find((request) => request.method === "PATCH")?.body).toStrictEqual({
      credential_secret: null,
    });
  });

  it("names a secret for an index that had none", async () => {
    const { server, user } = renderAsManager(PAGE, {
      "GET /api/v1/package-indexes/team": {
        status: 200,
        body: { ...TEAM, credential_secret: null, credential_environments: [] },
      },
      "PATCH /api/v1/package-indexes/team": { status: 200, body: TEAM },
    });
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    const secret = within(dialog).getByRole("textbox", { name: /Credential secret/ });
    expect(secret).toHaveValue("");
    await user.type(secret, "team-index");

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(server.sent.find((request) => request.method === "PATCH")?.body).toStrictEqual({
      credential_secret: "team-index",
    });
  });

  it("closes without a request when nothing changed", async () => {
    const { server, user } = renderAsManager(PAGE, {});
    const edit = await screen.findByRole("button", { name: "Edit package index team" });
    await user.click(edit);
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(edit).toHaveFocus();
    });
    expect(writes(server)).toEqual([]);
    expect(server.sent.some((request) => request.path === "/api/v1/sign-in/session")).toBe(false);
  });

  it("keeps the edit open with the server's refusal of a taken URL beside the URL", async () => {
    const { user } = renderAsManager(PAGE, {
      "PATCH /api/v1/package-indexes/team": {
        status: 409,
        body: {
          detail:
            "The package index 'mirror' already has this URL. Use that index, or remove it first (`lakana index delete mirror`).",
          code: "already_exists",
          field: "url",
        },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    const url = within(dialog).getByRole("textbox", { name: "URL" });
    await user.clear(url);
    await user.type(url, "https://artifacts.example.net/simple");

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "The package index 'mirror' already has this URL.",
    );
    expect(url).toHaveAttribute("aria-invalid", "true");
    expect(url).toHaveValue("https://artifacts.example.net/simple");
  });

  it("puts a refusal to move the bound secret beside the URL", async () => {
    const detail =
      "Changing the URL of package index 'team' would send secret 'team-index' of environment 'prod' to another host. Ask someone who may manage secrets in 'prod' to change it.";
    const { user } = renderAsManager(PAGE, {
      "PATCH /api/v1/package-indexes/team": {
        status: 403,
        body: {
          detail,
          code: "secret_binding_refused",
          reason: "url_moves_bound_secret",
          field: "url",
        },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    const url = within(dialog).getByRole("textbox", { name: "URL" });
    await user.clear(url);
    await user.type(url, "https://elsewhere.example.org/simple");

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(detail);
    expect(url).toHaveAttribute("aria-invalid", "true");
    expect(within(dialog).getByRole("textbox", { name: /Credential secret/ })).not.toHaveAttribute(
      "aria-invalid",
    );
  });

  it("shows above the form a refusal naming a field Edit does not show", async () => {
    const { user } = renderAsManager(PAGE, {
      "PATCH /api/v1/package-indexes/team": {
        status: 409,
        body: {
          detail: "A package index named 'team' already exists.",
          code: "already_exists",
          field: "name",
        },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    await user.clear(within(dialog).getByRole("textbox", { name: /Credential secret/ }));

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("already exists");
    for (const textbox of within(dialog).getAllByRole("textbox")) {
      expect(textbox).not.toHaveAttribute("aria-invalid");
    }
  });

  it("says the index is gone when saving an edit", async () => {
    const { server, user } = renderAsManager(PAGE, {
      "PATCH /api/v1/package-indexes/team": {
        status: 404,
        body: { detail: "No package index named 'team'.", code: "not_found" },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    await user.clear(within(dialog).getByRole("textbox", { name: /Credential secret/ }));

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "This index no longer exists: someone removed it, so nothing was saved.",
    );
    expect(within(dialog).queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
    server.route({ "GET /api/v1/package-indexes": { status: 200, body: [] } });
    await user.click(within(dialog).getByRole("button", { name: "Back to Package indexes" }));

    expect(
      await screen.findByRole("heading", { level: 1, name: "Package indexes" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(writes(server)).toEqual(["PATCH /api/v1/package-indexes/team"]);
  });

  it("asks for a URL before saving", async () => {
    const { server, user } = renderAsManager(PAGE, {});
    await user.click(await screen.findByRole("button", { name: "Edit package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit team" });
    await user.clear(within(dialog).getByRole("textbox", { name: "URL" }));

    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(within(dialog).getByText("Enter the index's URL.")).toBeInTheDocument();
    expect(within(dialog).getByRole("textbox", { name: "URL" })).toHaveFocus();
    expect(writes(server)).toEqual([]);
  });

  it("removes the index once its name is typed and goes back to the list", async () => {
    const { server, user } = renderAsManager(PAGE, {
      "GET /api/v1/sign-in/session": STALE_SESSION,
      "DELETE /api/v1/package-indexes/team": { status: 204 },
    });
    await user.click(await screen.findByRole("button", { name: "Remove package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove team?" });
    expect(dialog).toHaveTextContent(
      "Projects whose lock names it stop running until it is registered again.",
    );
    const submit = within(dialog).getByRole("button", { name: "Remove index" });
    expect(submit).toBeDisabled();
    const typed = within(dialog).getByRole("textbox", { name: "Type team to remove it" });
    await user.type(typed, "tea");
    expect(submit).toBeDisabled();
    await user.click(submit);
    expect(writes(server)).toEqual([]);

    await user.type(typed, "m");
    await user.click(submit);

    expect(
      await screen.findByRole("heading", { level: 1, name: "Package indexes" }),
    ).toBeInTheDocument();
    expect(writes(server)).toEqual(["DELETE /api/v1/package-indexes/team"]);
    expect(server.sent.some((request) => request.path === "/api/v1/sign-in/session")).toBe(false);
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Package indexes" })).toHaveFocus();
    });
  });

  it("says the index was already gone", async () => {
    const { server, user } = renderAsManager(PAGE, {
      "DELETE /api/v1/package-indexes/team": {
        status: 404,
        body: { detail: "No package index named 'team'.", code: "not_found" },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Remove package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove team?" });
    await user.type(
      within(dialog).getByRole("textbox", { name: "Type team to remove it" }),
      "team",
    );

    await user.click(within(dialog).getByRole("button", { name: "Remove index" }));

    expect(await within(dialog).findByRole("status")).toHaveTextContent(
      "This index was already removed.",
    );
    expect(within(dialog).queryByRole("button", { name: "Remove index" })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Done" }));

    expect(
      await screen.findByRole("heading", { level: 1, name: "Package indexes" }),
    ).toBeInTheDocument();
    expect(writes(server)).toEqual(["DELETE /api/v1/package-indexes/team"]);
  });

  it("keeps the index with Try again when the server does not answer the removal", async () => {
    const { server, user } = renderAsManager(PAGE, {
      "DELETE /api/v1/package-indexes/team": { status: 502, body: { detail: "Bad Gateway" } },
    });
    await user.click(await screen.findByRole("button", { name: "Remove package index team" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove team?" });
    await user.type(
      within(dialog).getByRole("textbox", { name: "Type team to remove it" }),
      "team",
    );

    await user.click(within(dialog).getByRole("button", { name: "Remove index" }));

    const retry = await within(dialog).findByRole("button", { name: "Try again" });
    expect(within(dialog).getByRole("alert")).toHaveTextContent("the index was not removed");
    expect(within(dialog).getByRole("alert")).not.toHaveTextContent("Bad Gateway");
    server.route({ "DELETE /api/v1/package-indexes/team": { status: 204 } });
    await user.click(retry);

    expect(
      await screen.findByRole("heading", { level: 1, name: "Package indexes" }),
    ).toBeInTheDocument();
    expect(writes(server)).toEqual([
      "DELETE /api/v1/package-indexes/team",
      "DELETE /api/v1/package-indexes/team",
    ]);
  });

  it("Cancel closes a dialog, changes nothing, and gives the focus back", async () => {
    const { server, user } = renderAsManager(PAGE, {});
    const remove = await screen.findByRole("button", { name: "Remove package index team" });
    await user.click(remove);
    const dialog = await screen.findByRole("dialog", { name: "Remove team?" });

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(remove).toHaveFocus();
    });
    expect(writes(server)).toEqual([]);
  });

  it("closes Add with its × and gives the focus back to Add index", async () => {
    const { server, user } = renderAsManager(LIST, {});
    const add = await screen.findByRole("button", { name: "Add index" });
    await user.click(add);
    const dialog = await screen.findByRole("dialog", { name: "Add a package index" });

    await user.click(within(dialog).getByRole("button", { name: "Close dialog" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(add).toHaveFocus();
    });
    expect(writes(server)).toEqual([]);
  });
});
