import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConnectionEnvironmentOut } from "../api";
import { MeContext } from "../shell/me";
import {
  aConnection,
  ENVIRONMENTS_ROUTE,
  READABLE_ROUTE,
  readableRoute,
} from "../test/connections";
import { fakeServer, type FakeRoute, type FakeServer } from "../test/server";
import { MemoryStorage } from "../test/storage";
import { fakeWebAuthn } from "../test/webauthn";
import { AreaScreen } from "./ConnectionsScreen";
import { writeFilter } from "./remember";

const CREATE = "POST /api/v1/environments/prod/connections";
const MANAGER: ConnectionEnvironmentOut[] = [
  { name: "dev", actions: ["create", "test", "name_secret"] },
  { name: "prod", actions: ["create", "test", "name_secret"] },
];
const ME = { name: "kim.lee", admin: false, noAccessYet: false, mayDeploy: false, picture: null };
const PASSWORD = "Tr0ub4dor-and-3-horses";
const STEP_UP: Record<string, FakeRoute> = {
  "POST /api/v1/sign-in/step-up/options": {
    status: 200,
    body: { ceremony_id: "c-1", public_key: {} },
  },
  "POST /api/v1/sign-in/step-up": { status: 204 },
};

/**
 * Shows where the router is, for the test to read.
 *
 * @returns The path, in an output element.
 */
function Where(): React.JSX.Element {
  const location = useLocation();
  return <output data-testid="where">{location.pathname}</output>;
}

/**
 * Renders the Add form as `kim.lee`, at `/connections/new`, with the connection's page behind
 * it.
 *
 * @param environments - The environments the server lists.
 * @param routes - More routes.
 * @returns The fake server and a user-event session.
 */
function renderAdd(
  environments: readonly ConnectionEnvironmentOut[] = MANAGER,
  routes: Record<string, FakeRoute> = {},
): { server: FakeServer; user: UserEvent } {
  const server = fakeServer({
    [ENVIRONMENTS_ROUTE]: { status: 200, body: environments },
    [READABLE_ROUTE]: readableRoute(environments.map(({ name }) => name)),
    "GET /api/v1/environments/dev/connections/crm": {
      status: 200,
      body: aConnection({ environment: "dev", last_test: null }),
    },
    ...routes,
  });
  const user = userEvent.setup();
  render(
    <MeContext value={ME}>
      <MemoryRouter initialEntries={["/connections/new"]}>
        <Routes>
          <Route path="/connections/*" element={<AreaScreen />} />
        </Routes>
        <Where />
      </MemoryRouter>
    </MeContext>,
  );
  return { server, user };
}

/**
 * The requests that change something, as `METHOD path`.
 *
 * @param server - The fake server.
 * @returns The writes.
 */
function writes(server: FakeServer): string[] {
  return server.sent
    .filter((request) => request.method !== "GET")
    .map((request) => `${request.method} ${request.path}`);
}

/**
 * Picks an option of a Select.
 *
 * @param user - The user-event session.
 * @param button - The Select's button name.
 * @param option - The option's name.
 */
async function choose(user: UserEvent, button: RegExp, option: string): Promise<void> {
  await user.click(screen.getByRole("button", { name: button }));
  await user.click(await screen.findByRole("option", { name: option }));
}

/**
 * Fills a PostgreSQL connection `crm` with its password.
 *
 * @param user - The user-event session.
 */
async function fillPostgres(user: UserEvent): Promise<void> {
  await user.type(await screen.findByRole("textbox", { name: "Name" }), "crm");
  await user.type(screen.getByRole("textbox", { name: "host" }), "db.example.org");
  await user.type(screen.getByRole("textbox", { name: "database" }), "crm");
  await user.type(screen.getByRole("textbox", { name: "user" }), "loader");
  await user.type(screen.getByLabelText("password"), PASSWORD);
}

/**
 * Serves the create: a step-up first when asked, then the new connection.
 *
 * @param stepUpFirst - Whether the first try is refused with StepUpRequired.
 * @returns The route.
 */
function created(stepUpFirst = false): FakeRoute {
  let tries = 0;
  return () => {
    tries += 1;
    return stepUpFirst && tries === 1
      ? { status: 403, body: { code: "step_up_required", detail: "Touch your passkey." } }
      : { status: 201, body: aConnection({ environment: "dev", last_test: null }) };
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ConnectionForm, add", () => {
  it("asks the environment and the kind first, and the kinds are the nine with a line each", async () => {
    renderAdd();

    expect(
      await screen.findByRole("heading", { level: 1, name: "Add connection" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Connections" })).toHaveAttribute(
      "href",
      "/connections",
    );
    const environment = await screen.findByRole("button", { name: "Environment: dev" });
    const kinds = screen.getByRole("radiogroup", { name: "Kind" });
    const name = screen.getByRole("textbox", { name: "Name" });
    expect(environment.compareDocumentPosition(kinds)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(kinds.compareDocumentPosition(name)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    const radios = within(kinds).getAllByRole("radio");
    expect(radios.map((radio) => radio.closest("label")?.textContent)).toEqual([
      "PostgreSQL",
      "MariaDB",
      "SQLite file",
      "HTTP API",
      "S3",
      "Google Cloud Storage",
      "Azure Blob Storage",
      "Directory",
      "TCP",
    ]);
    expect(within(kinds).getByRole("radio", { name: "PostgreSQL" })).toBeChecked();
    expect(within(kinds).getByRole("radio", { name: "TCP" })).toHaveAccessibleDescription(
      "Any host and port, for your own client, with secret keys of your choice.",
    );
    expect(within(kinds).getByRole("radio", { name: "S3" })).toHaveAccessibleDescription(
      "An S3 bucket, or a store that speaks S3, with an access key.",
    );
  });

  it("offers only environments that allow create, starting at the list's filter", async () => {
    const storage = new MemoryStorage();
    vi.spyOn(window, "localStorage", "get").mockReturnValue(storage);
    writeFilter("kim.lee", "prod", storage);
    const { user } = renderAdd([
      { name: "dev", actions: ["test"] },
      { name: "prod", actions: ["create", "test"] },
      { name: "staging", actions: ["create"] },
    ]);

    await user.click(await screen.findByRole("button", { name: "Environment: prod" }));

    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual([
      "prod",
      "staging",
    ]);
  });

  it("marks a protected environment in the picker and its list", async () => {
    const { user } = renderAdd(MANAGER, {
      [READABLE_ROUTE]: readableRoute(["dev", "prod"], ["prod"]),
    });

    await user.click(await screen.findByRole("button", { name: "Environment: dev" }));
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual([
      "dev",
      "● prod · protected",
    ]);
    await user.click(screen.getByRole("option", { name: /prod/u }));
    expect(
      await screen.findByRole("button", { name: "Environment: prod, protected" }),
    ).toHaveTextContent("● prod · protected");
  });

  it("offers the environments and says when their protection cannot be read", async () => {
    const { user } = renderAdd(MANAGER, {
      [READABLE_ROUTE]: { status: 503, body: { detail: "The storage did not answer." } },
    });

    expect(await screen.findByRole("radiogroup", { name: "Kind" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Environment: dev, protection unknown" }));
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual([
      "dev · protection unknown",
      "prod · protection unknown",
    ]);
  });

  it("says who may add a connection when no environment allows it", async () => {
    renderAdd([{ name: "prod", actions: ["test"] }]);

    expect(
      await screen.findByText(
        "You may not add connections in any environment. Ask an administrator for MANAGE_CONNECTION.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
  });

  it("offers Try again when the environments cannot be read", async () => {
    const { server, user } = renderAdd(MANAGER, {
      [ENVIRONMENTS_ROUTE]: { status: 500, body: { detail: "The database is not reachable." } },
    });

    await user.click(await screen.findByRole("button", { name: "Try again" }));
    server.route({ [ENVIRONMENTS_ROUTE]: { status: 200, body: MANAGER } });
    await user.click(await screen.findByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("radiogroup", { name: "Kind" })).toBeInTheDocument();
  });

  it("shows only the chosen kind's fields, and http's follow auth", async () => {
    const { user } = renderAdd();
    const kinds = await screen.findByRole("radiogroup", { name: "Kind" });

    expect(screen.getByRole("textbox", { name: "host" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "port (optional)" })).toHaveAttribute(
      "placeholder",
      "5432",
    );
    expect(screen.getByRole("button", { name: /^tls/ })).toHaveTextContent(
      "encrypted, certificate checked",
    );

    await user.click(within(kinds).getByRole("radio", { name: "HTTP API" }));

    expect(screen.queryByRole("textbox", { name: "host" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "base_url" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "username" })).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Secret" })).not.toBeInTheDocument();

    await choose(user, /^auth/, "basic");

    expect(screen.getByRole("textbox", { name: "username" })).toBeRequired();
    expect(screen.getByLabelText("password")).toBeRequired();

    await choose(user, /^auth/, "API key");

    expect(screen.queryByRole("textbox", { name: "username" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "api_key_name" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "In a header" })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: "In the query" }));
    expect(screen.getByRole("radio", { name: "In the query" })).toBeChecked();
    expect(screen.getByLabelText("api_key")).toBeInTheDocument();

    await user.click(within(kinds).getByRole("radio", { name: "S3" }));

    expect(
      screen.getByRole("textbox", { name: "endpoint (optional)" }),
    ).toHaveAccessibleDescription("Leave it empty for the region's default.");
    expect(screen.getByLabelText("secret_access_key")).toBeRequired();
    expect(screen.getByLabelText("session_token (optional)")).not.toBeRequired();

    await user.click(within(kinds).getByRole("radio", { name: "Directory" }));

    expect(screen.getByRole("textbox", { name: "root" })).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup", { name: "Secret" })).not.toBeInTheDocument();
  });

  it("offers an existing secret only where the environment allows name_secret", async () => {
    const { user, server } = renderAdd([
      { name: "dev", actions: ["create"] },
      { name: "prod", actions: ["create", "name_secret"] },
    ]);

    await screen.findByRole("radiogroup", { name: "Kind" });
    expect(screen.queryByRole("radiogroup", { name: "Secret" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("password")).toBeInTheDocument();

    await choose(user, /^Environment/, "prod");
    const secret = screen.getByRole("radiogroup", { name: "Secret" });
    expect(within(secret).getByRole("radio", { name: "New values" })).toBeChecked();
    await user.click(within(secret).getByRole("radio", { name: "An existing secret of prod" }));

    expect(screen.queryByLabelText("password")).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Secret name" }), "crm-password");

    // Another kind keeps the secret's name; New values starts empty.
    await user.click(screen.getByRole("radio", { name: "MariaDB" }));
    expect(screen.getByRole("textbox", { name: "Secret name" })).toHaveValue("crm-password");
    await user.click(screen.getByRole("radio", { name: "PostgreSQL" }));
    await user.click(screen.getByRole("radio", { name: "New values" }));
    expect(screen.getByLabelText("password")).toHaveValue("");
    await user.click(screen.getByRole("radio", { name: "An existing secret of prod" }));
    expect(screen.getByRole("textbox", { name: "Secret name" })).toHaveValue("");

    await choose(user, /^Environment/, "dev");
    expect(screen.queryByRole("textbox", { name: "Secret name" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("password")).toBeInTheDocument();

    await choose(user, /^Environment/, "prod");
    await user.click(screen.getByRole("radio", { name: "An existing secret of prod" }));
    await user.type(screen.getByRole("textbox", { name: "Secret name" }), "crm-password");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "host" }), "db.example.org");
    await user.type(screen.getByRole("textbox", { name: "database" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "user" }), "loader");
    server.route({ [CREATE]: created() });
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(writes(server)).toEqual([CREATE]);
    });
    expect(server.sent.find((request) => request.method === "POST")?.body).toEqual({
      name: "crm",
      kind: "postgresql",
      address: { host: "db.example.org", database: "crm" },
      settings: { user: "loader" },
      secret: "crm-password",
    });
  });

  it("each secret value input is a password field the browser neither fills nor saves", async () => {
    const { user } = renderAdd();
    const kinds = await screen.findByRole("radiogroup", { name: "Kind" });
    // Every input of the secret but the radios, the key file and a tcp key's name.
    const passwordFields = (): HTMLElement[] => {
      const names = screen.queryAllByRole("textbox", { name: /^Key \d+ name$/ });
      return [
        ...document.querySelectorAll<HTMLElement>(".secret-fields input:not([type=radio])"),
      ].filter((input) => input.getAttribute("type") !== "file" && !names.includes(input));
    };
    const check = (count: number): void => {
      const inputs = passwordFields();
      expect(inputs).toHaveLength(count);
      for (const input of inputs) {
        expect(input).toHaveAttribute("type", "password");
        expect(input).toHaveAttribute("autocomplete", "new-password");
      }
    };

    check(1);
    await user.click(within(kinds).getByRole("radio", { name: "S3" }));
    check(2);
    await user.click(within(kinds).getByRole("radio", { name: "Google Cloud Storage" }));
    check(1);
    await user.click(within(kinds).getByRole("radio", { name: "Azure Blob Storage" }));
    check(1);
    expect(screen.getByLabelText("account_key")).toBeRequired();
    await user.click(screen.getByRole("radio", { name: "SAS token" }));
    expect(screen.queryByLabelText("account_key")).not.toBeInTheDocument();
    check(1);
    await user.click(within(kinds).getByRole("radio", { name: "TCP" }));
    check(0);
    await user.click(screen.getByRole("button", { name: "Add a key" }));
    await user.click(screen.getByRole("button", { name: "Add a key" }));
    expect(screen.getAllByRole("textbox", { name: /^Key \d+ name$/ })).toHaveLength(2);
    // The key's name is not a secret; its value is.
    check(2);
  });

  it("checks the name on blur with the server's sentence", async () => {
    const { user } = renderAdd();
    const name = await screen.findByRole("textbox", { name: "Name" });
    const rule =
      "Connection names are lower-case letters, digits and '-', start with a letter, and have at most 63 characters.";

    await user.type(name, "CRM_main");
    expect(screen.queryByText(rule)).not.toBeInTheDocument();
    await user.tab();

    expect(name).toHaveAccessibleDescription(rule);
    expect(name).toHaveAttribute("aria-invalid", "true");

    await user.clear(name);
    await user.type(name, "crm-main");
    await user.tab();

    expect(screen.queryByText(rule)).not.toBeInTheDocument();
    expect(name).not.toHaveAttribute("aria-invalid");
  });

  it("checks a tcp key's name, keeps at most 16 keys, and removes one", async () => {
    const { user, server } = renderAdd();
    const kinds = await screen.findByRole("radiogroup", { name: "Kind" });
    await user.click(within(kinds).getByRole("radio", { name: "TCP" }));
    const add = screen.getByRole("button", { name: "Add a key" });

    await user.click(add);
    const key = screen.getByRole("textbox", { name: "Key 1 name" });
    // The new row takes the focus, so Add a key can be pressed again from the keyboard.
    expect(key).toHaveFocus();
    await user.type(key, "Api-User");
    await user.tab();
    expect(key).toHaveAccessibleDescription(
      "Key names are lower-case letters, digits and '_', start with a letter, and have at most 32 characters.",
    );
    await user.clear(key);
    await user.type(key, "api_user");
    await user.tab();
    expect(key).not.toHaveAttribute("aria-invalid");
    await user.type(screen.getByLabelText("Key 1 value"), "loader");

    for (let row = 2; row <= 16; row += 1) {
      await user.click(screen.getByRole("button", { name: "Add a key" }));
      expect(screen.getByRole("textbox", { name: `Key ${String(row)} name` })).toHaveFocus();
    }
    // Every row's fields and Remove have names of their own.
    expect(screen.getByLabelText("Key 16 value")).toHaveAttribute("type", "password");
    expect(screen.getByRole("button", { name: "Remove key 16" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add a key" })).not.toBeInTheDocument();
    expect(screen.getByText("A connection holds at most 16 secret keys.")).toBeInTheDocument();
    expect(document.body).not.toHaveFocus();

    for (let row = 16; row > 1; row -= 1) {
      await user.click(screen.getByRole("button", { name: `Remove key ${String(row)}` }));
      expect(screen.getByRole("button", { name: "Add a key" })).toHaveFocus();
    }
    expect(screen.getAllByRole("textbox", { name: /^Key \d+ name$/ })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Add a key" }));
    const second = screen.getByRole("textbox", { name: "Key 2 name" });
    await user.type(second, "api_user");
    await user.type(screen.getByLabelText("Key 2 value"), "again");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "ledger");
    await user.type(screen.getByRole("textbox", { name: "host" }), "ledger.internal");
    await user.type(screen.getByRole("textbox", { name: "port" }), "7000");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(second).toHaveAccessibleDescription("Each key is named once.");
    expect(writes(server)).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Remove key 2" }));
    server.route({ "POST /api/v1/environments/dev/connections": created() });
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(writes(server)).toEqual(["POST /api/v1/environments/dev/connections"]);
    });
    expect(server.sent.find((request) => request.method === "POST")?.body).toEqual({
      name: "ledger",
      kind: "tcp",
      address: { host: "ledger.internal", port: 7000 },
      settings: {},
      secret_values: { api_user: "loader" },
    });
    // About forty clicks and a dozen typed fields: under coverage on a busy runner, over 5 s.
  }, 15_000);

  it("reads a CA certificate file without showing it, and refuses one over 64 KiB", async () => {
    const { user, server } = renderAdd();
    const pem =
      "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQ2E=\n-----END CERTIFICATE-----\n";
    const file = await screen.findByLabelText("ca_certificate (optional)");
    expect(file).toHaveAttribute("type", "file");
    expect(file).toHaveAttribute("accept", ".pem,.crt,.cer");

    // A dialog closed without a file changes nothing.
    fireEvent.change(file, { target: { files: [] } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    await user.upload(file, new File(["x".repeat(65_537)], "huge.pem"));
    expect(await screen.findByText("A CA certificate file holds at most 64 KiB.")).toBeVisible();
    expect(file).toHaveValue("");

    await user.upload(file, new File([pem], "ca.pem"));
    expect(await screen.findByText("A CA certificate is read; Save sends it.")).toBeInTheDocument();
    expect(
      screen.queryByText("A CA certificate file holds at most 64 KiB."),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("MIIBszCC");

    await user.click(screen.getByRole("button", { name: "Remove the CA certificate" }));
    expect(screen.queryByText("A CA certificate is read; Save sends it.")).not.toBeInTheDocument();
    expect(file).toHaveFocus();

    // Another kind starts afresh: the file input shows no file the form no longer holds.
    await user.upload(file, new File([pem], "ca.pem"));
    await screen.findByText("A CA certificate is read; Save sends it.");
    await user.click(screen.getByRole("radio", { name: "MariaDB" }));
    expect(screen.queryByText("A CA certificate is read; Save sends it.")).not.toBeInTheDocument();
    expect(screen.getByLabelText("ca_certificate (optional)")).toHaveValue("");
    await user.click(screen.getByRole("radio", { name: "PostgreSQL" }));

    await user.upload(
      screen.getByLabelText("ca_certificate (optional)"),
      new File([pem], "ca.pem"),
    );
    await screen.findByText("A CA certificate is read; Save sends it.");
    await fillPostgres(user);
    server.route({ "POST /api/v1/environments/dev/connections": created() });
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(writes(server)).toEqual(["POST /api/v1/environments/dev/connections"]);
    });
    expect(server.sent.find((request) => request.method === "POST")?.body).toMatchObject({
      settings: { user: "loader", ca_certificate: pem },
    });
  });

  it("says so when a file cannot be read", async () => {
    const { user } = renderAdd();
    const file = await screen.findByLabelText("ca_certificate (optional)");
    const broken = new File(["x"], "ca.pem");
    vi.spyOn(broken, "text").mockRejectedValue(new DOMException("gone", "NotReadableError"));

    await user.upload(file, broken);

    expect(
      await screen.findByText("The file could not be read; choose it again."),
    ).toBeInTheDocument();
  });

  it("reads a service account key from a file into the field, without showing it", async () => {
    const { user, server } = renderAdd();
    const kinds = await screen.findByRole("radiogroup", { name: "Kind" });
    await user.click(within(kinds).getByRole("radio", { name: "Google Cloud Storage" }));
    const key = '{"type": "service_account", "private_key": "-----BEGIN PRIVATE KEY-----x"}';
    const file = screen.getByLabelText("Read the key from a file…");

    await user.upload(file, new File(["y".repeat(65_537)], "huge.json"));
    expect(await screen.findByText("A key file holds at most 64 KiB.")).toBeVisible();
    expect(screen.getByLabelText("service_account_json")).toHaveValue("");

    await user.upload(file, new File([key], "key.json"));
    await waitFor(() => {
      expect(screen.getByLabelText("service_account_json")).not.toHaveValue("");
    });
    expect(screen.getByLabelText("service_account_json")).toHaveAttribute("type", "password");
    expect(document.body.textContent).not.toContain("PRIVATE KEY");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "events");
    await user.type(screen.getByRole("textbox", { name: "bucket" }), "lakana-events");
    server.route({ "POST /api/v1/environments/dev/connections": created() });
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(writes(server)).toEqual(["POST /api/v1/environments/dev/connections"]);
    });
    expect(server.sent.find((request) => request.method === "POST")?.body).toEqual({
      name: "events",
      kind: "gcs",
      address: { bucket: "lakana-events" },
      settings: {},
      secret_values: { service_account_json: key },
    });
  });

  it("sends the secret only in the create and forgets it after the save", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
      vi.spyOn(console, level),
    );
    const { user, server } = renderAdd(MANAGER, {
      "POST /api/v1/environments/dev/connections": created(),
    });
    await fillPostgres(user);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("button", { name: "Test now" })).toBeInTheDocument();
    const carrying = server.sent.filter((request) =>
      JSON.stringify([request.path, request.headers, request.body]).includes(PASSWORD),
    );
    expect(carrying.map((request) => `${request.method} ${request.path}`)).toEqual([
      "POST /api/v1/environments/dev/connections",
    ]);
    expect(carrying[0]?.body).toMatchObject({ secret_values: { password: PASSWORD } });
    expect(document.body.textContent).not.toContain(PASSWORD);
    for (const input of document.querySelectorAll("input, textarea")) {
      expect((input as HTMLInputElement).value).not.toContain(PASSWORD);
    }
    expect(screen.getByTestId("where")).not.toHaveTextContent(PASSWORD);
    for (const storage of [localStorage, sessionStorage]) {
      for (let index = 0; index < storage.length; index += 1) {
        const key = String(storage.key(index));
        expect(`${key}=${String(storage.getItem(key))}`).not.toContain(PASSWORD);
      }
    }
    for (const spy of spies) {
      expect(JSON.stringify(spy.mock.calls.map(String))).not.toContain(PASSWORD);
    }
  });

  it("asks for a passkey touch and sends again", async () => {
    const webauthn = fakeWebAuthn();
    const { user, server } = renderAdd(MANAGER, {
      ...STEP_UP,
      "POST /api/v1/environments/dev/connections": created(true),
    });
    await fillPostgres(user);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("button", { name: "Test now" })).toBeInTheDocument();
    expect(webauthn.get).toHaveBeenCalledTimes(1);
    expect(writes(server)).toEqual([
      "POST /api/v1/environments/dev/connections",
      "POST /api/v1/sign-in/step-up/options",
      "POST /api/v1/sign-in/step-up",
      "POST /api/v1/environments/dev/connections",
    ]);
  });

  it("without a passkey says to add one", async () => {
    fakeWebAuthn();
    const { user } = renderAdd(MANAGER, {
      "POST /api/v1/environments/dev/connections": created(true),
      "POST /api/v1/sign-in/step-up/options": {
        status: 409,
        body: { code: "no_passkey", detail: "You have no passkey." },
      },
    });
    await fillPostgres(user);

    await user.click(screen.getByRole("button", { name: "Save" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Your account has no passkey yet, and this action needs a passkey touch.",
    );
    expect(within(alert).getByRole("link", { name: "Add a passkey" })).toHaveAttribute(
      "href",
      "/account",
    );
    expect(screen.getByLabelText("password")).toHaveValue(PASSWORD);
  });

  it("shows the server's 422 above the form and keeps the fields", async () => {
    const { user, server } = renderAdd(MANAGER, {
      "POST /api/v1/environments/dev/connections": {
        status: 422,
        body: {
          code: "invalid",
          detail: "address.host: db .example.org is not a host name.",
        },
      },
    });
    await fillPostgres(user);

    await user.click(screen.getByRole("button", { name: "Save" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("address.host: db .example.org is not a host name.");
    expect(alert.compareDocumentPosition(screen.getByRole("textbox", { name: "host" }))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    expect(alert).not.toHaveTextContent(PASSWORD);
    expect(screen.getByRole("textbox", { name: "host" })).toHaveValue("db.example.org");
    expect(screen.getByLabelText("password")).toHaveValue(PASSWORD);
    expect(screen.getByTestId("where")).toHaveTextContent("/connections/new");
    expect(writes(server)).toEqual(["POST /api/v1/environments/dev/connections"]);
  });

  it("sends nothing while a required field is empty", async () => {
    const { user, server } = renderAdd();
    await user.type(await screen.findByRole("textbox", { name: "Name" }), "crm");

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(writes(server)).toEqual([]);
    expect(screen.getByRole("textbox", { name: "host" })).toHaveAttribute("aria-invalid", "true");
  });

  it("marks a missing password on Save, focuses it, and clears the mark as it is typed", async () => {
    const { user, server } = renderAdd();
    await user.type(await screen.findByRole("textbox", { name: "Name" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "host" }), "db.example.org");
    await user.type(screen.getByRole("textbox", { name: "database" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "user" }), "loader");
    const password = screen.getByLabelText("password");
    expect(password).not.toHaveAttribute("aria-invalid");

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(writes(server)).toEqual([]);
    expect(password).toHaveAttribute("aria-invalid", "true");
    expect(password).toHaveFocus();
    expect(password).toHaveAccessibleDescription((password as HTMLInputElement).validationMessage);
    expect(password).not.toHaveAccessibleDescription("");
    await user.type(password, "x");
    expect(password).not.toHaveAttribute("aria-invalid");
    expect(password).not.toHaveAttribute("aria-describedby");
  });

  it("names a missing value in its own words when the browser gives none, with no tooltip", async () => {
    const { user } = renderAdd();
    await user.type(await screen.findByRole("textbox", { name: "Name" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "host" }), "db.example.org");
    await user.type(screen.getByRole("textbox", { name: "database" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "user" }), "loader");
    const password = screen.getByLabelText("password");
    // No browser tooltip on hover beside the sentence under the field (Firefox).
    expect(password).toHaveAttribute("title", "");
    Object.defineProperty(password, "validationMessage", { value: "" });

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(password).toHaveAttribute("aria-invalid", "true");
    expect(password).toHaveAccessibleDescription("Give this value.");
  });

  it("drops a key file read after its field is gone", async () => {
    const { user, server } = renderAdd();
    const kinds = await screen.findByRole("radiogroup", { name: "Kind" });
    await user.click(within(kinds).getByRole("radio", { name: "Google Cloud Storage" }));
    let finish: (text: string) => void = () => undefined;
    const file = new File(["{}"], "key.json");
    Object.defineProperty(file, "text", {
      value: () =>
        new Promise<string>((resolve) => {
          finish = resolve;
        }),
    });
    await user.upload(screen.getByLabelText("Read the key from a file…"), file);
    await user.click(within(kinds).getByRole("radio", { name: "S3" }));

    // Without its field the key has nowhere to go; nothing throws and nothing is sent.
    finish(SENTINEL);
    await Promise.resolve();
    await Promise.resolve();
    for (const input of document.querySelectorAll("input")) {
      expect(input.value).not.toContain(SENTINEL);
    }
    expect(writes(server)).toEqual([]);
  });

  it("after the create goes to the page with the note and Test now", async () => {
    const { user } = renderAdd(MANAGER, {
      "POST /api/v1/environments/dev/connections": created(),
    });
    await fillPostgres(user);

    await user.click(screen.getByRole("button", { name: "Save" }));

    const note = await screen.findByText(
      "Created crm. Test it now to see that a worker can reach it.",
    );
    expect(note).toHaveAttribute("role", "status");
    expect(screen.getByTestId("where")).toHaveTextContent("/connections/dev/crm");
    await waitFor(() => {
      expect(note).toHaveFocus();
    });
    expect(await screen.findByRole("button", { name: "Test now" })).toHaveClass("button-primary");
  });
});

const CRM = "/api/v1/environments/prod/connections/crm";
const UPDATE = `PATCH ${CRM}`;
/** The stored connection Edit starts from, as a data engineer reads it: no `name_secret`. */
const STORED = aConnection({
  settings: { user: "loader" },
  actions: ["test", "update", "delete"],
});
const MANAGING = { ...STORED, actions: ["test", "update", "delete", "name_secret"] } as const;

/**
 * Serves the update: a step-up first when asked, then the connection as saved, changed after
 * its last test.
 *
 * @param stepUpFirst - Whether the first try is refused with StepUpRequired.
 * @returns The route.
 */
function saved(stepUpFirst = false): FakeRoute {
  let tries = 0;
  return () => {
    tries += 1;
    return stepUpFirst && tries === 1
      ? { status: 403, body: { code: "step_up_required", detail: "Touch your passkey." } }
      : { status: 200, body: { ...STORED, updated_at: "2026-11-03T10:00:00Z" } };
  };
}

/**
 * Renders Edit of `prod/crm` as `kim.lee`, with the connection's page behind it.
 *
 * @param connection - The connection the server holds.
 * @param routes - More routes.
 * @returns The fake server and a user-event session.
 */
function renderEdit(
  connection: ReturnType<typeof aConnection> = STORED,
  routes: Record<string, FakeRoute> = {},
): { server: FakeServer; user: UserEvent } {
  const server = fakeServer({
    [`GET ${CRM}`]: { status: 200, body: connection },
    ...routes,
  });
  const user = userEvent.setup();
  render(
    <MeContext value={ME}>
      <MemoryRouter initialEntries={["/connections/prod/crm/edit"]}>
        <Routes>
          <Route path="/connections/*" element={<AreaScreen />} />
        </Routes>
        <Where />
      </MemoryRouter>
    </MeContext>,
  );
  return { server, user };
}

/**
 * Types a new host over the stored one.
 *
 * @param user - The user-event session.
 * @param host - The new host.
 */
async function changeHost(user: UserEvent, host = "db2.internal"): Promise<void> {
  const field = await screen.findByRole("textbox", { name: "host" });
  await user.clear(field);
  await user.type(field, host);
}

/**
 * The body of the one update sent.
 *
 * @param server - The fake server.
 * @returns The body.
 */
function updateSent(server: FakeServer): unknown {
  const sent = server.sent.filter((request) => request.method === "PATCH");
  expect(sent).toHaveLength(1);
  return sent[0]?.body;
}

describe("ConnectionForm, edit", () => {
  it("shows the environment, kind and name as text and the fields from the connection", async () => {
    renderEdit();

    expect(await screen.findByRole("textbox", { name: "host" })).toHaveValue("db.example.org");
    expect(screen.getByRole("heading", { level: 1, name: "Edit" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "crm" })).toHaveAttribute(
      "href",
      "/connections/prod/crm",
    );
    const facts = screen.getByRole("region", { name: "Connection" });
    expect(within(facts).getByText("prod")).toBeInTheDocument();
    expect(within(facts).getByText("PostgreSQL")).toBeInTheDocument();
    expect(within(facts).getByText("crm")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
    expect(screen.queryByRole("radiogroup", { name: "Kind" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "host" })).toHaveValue("db.example.org");
    expect(screen.getByRole("textbox", { name: /^port/ })).toHaveValue("5432");
    expect(screen.getByRole("textbox", { name: "user" })).toHaveValue("loader");
    expect(screen.getByRole("radio", { name: "Keep crm-password" })).toBeChecked();
    expect(screen.queryByRole("radio", { name: /Another secret/ })).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Stop using a secret" })).toBeInTheDocument();
    expect(screen.queryByLabelText("password")).not.toBeInTheDocument();
  });

  it("shows a stored setting it has no word for as sent", async () => {
    renderEdit({ ...STORED, settings: { ...STORED.settings, tls: "post-quantum" } });

    const tls = await screen.findByRole("button", { name: /^tls/ });

    expect(tls).toHaveAccessibleName(expect.stringContaining("post-quantum") as string);
    expect(tls).not.toHaveTextContent("connections.tls");
  });

  it("says a kind it does not know cannot be edited here, with no form", async () => {
    renderEdit({ ...MANAGING, kind: "kafka" as never });

    expect(
      await screen.findByText(
        "This connection is of kind kafka, which this page has no fields for, so it cannot be edited here. Change it with the command line: lakana connection update crm --env prod, with the options the kind takes.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to crm" })).toHaveAttribute(
      "href",
      "/connections/prod/crm",
    );
    expect(screen.queryByRole("textbox", { name: "host" })).not.toBeInTheDocument();
  });

  it("says who may edit a connection of a kind it does not know to someone who may not", async () => {
    renderEdit({ ...STORED, kind: "kafka" as never, actions: ["test"] });

    expect(
      await screen.findByText(
        "You may not edit connections in prod. Ask an administrator for MANAGE_CONNECTION there.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/lakana connection update/)).not.toBeInTheDocument();
  });

  it("a host change without the right to manage secrets asks for the values and says why", async () => {
    const { user, server } = renderEdit(STORED, { [UPDATE]: saved() });

    expect(
      await screen.findByText(
        "You may not manage secrets in prod. A change of the address, TLS, CA certificate, or how the secret is sent, needs the secret's values again.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Keep crm-password" })).toBeEnabled();

    await changeHost(user);

    const keep = screen.getByRole("radio", { name: "Keep crm-password" });
    expect(keep).toBeDisabled();
    expect(keep).toHaveAccessibleDescription(
      "This change could send crm-password somewhere new; give its values again.",
    );
    expect(screen.getByRole("radio", { name: "New values" })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(writes(server)).toEqual([]);
    expect(screen.getByLabelText("password")).toHaveAttribute("aria-invalid", "true");

    await user.type(screen.getByLabelText("password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(updateSent(server)).toEqual({
      address: { host: "db2.internal" },
      secret_values: { password: PASSWORD },
    });
    expect(
      server.sent.filter((request) => JSON.stringify(request).includes(PASSWORD)),
    ).toHaveLength(1);
    expect(document.body.textContent).not.toContain(PASSWORD);
  });

  it("with the right to manage secrets a moving change may keep the secret and says where it goes", async () => {
    const { user, server } = renderEdit(MANAGING, { [UPDATE]: saved() });
    await changeHost(user);

    expect(screen.getByRole("radio", { name: "New values" })).toBeChecked();
    expect(screen.queryByText(/You may not manage secrets/)).not.toBeInTheDocument();
    const keep = screen.getByRole("radio", { name: "Keep crm-password" });
    expect(keep).toBeEnabled();
    await user.click(keep);
    expect(keep).toHaveAccessibleDescription("crm-password will be sent to the new address.");
    // Another key in the host keeps the person's choice.
    await user.type(screen.getByRole("textbox", { name: "host" }), "x");
    expect(keep).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(updateSent(server)).toEqual({ address: { host: "db2.internalx" } });
  });

  it("a change that does not move the secret keeps it without asking", async () => {
    const { user, server } = renderEdit(STORED, { [UPDATE]: saved() });
    const field = await screen.findByRole("textbox", { name: "user" });
    await user.clear(field);
    await user.type(field, "etl");

    expect(screen.getByRole("radio", { name: "Keep crm-password" })).toBeChecked();
    expect(screen.queryByLabelText("password")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(updateSent(server)).toEqual({ settings: { user: "etl" } });
  });

  it("binds another secret with the right to manage secrets, and offers new values where there is none", async () => {
    const { user, server } = renderEdit(MANAGING, { [UPDATE]: saved() });
    await user.click(await screen.findByRole("radio", { name: "Another secret of prod" }));
    await user.type(screen.getByRole("textbox", { name: "Secret name" }), "crm-reader");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(updateSent(server)).toEqual({ secret: "crm-reader" });
  });

  it("a connection without a secret starts at No secret and may be given new values", async () => {
    const { user, server } = renderEdit({ ...STORED, secret: null }, { [UPDATE]: saved() });

    expect(await screen.findByRole("radio", { name: "No secret" })).toBeChecked();
    expect(screen.queryByRole("radio", { name: /^Keep/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/You may not manage secrets/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "New values" }));
    const password = screen.getByLabelText("password");
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveAttribute("autocomplete", "new-password");
    expect(password).toHaveValue("");
    await user.type(password, PASSWORD);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(updateSent(server)).toEqual({ secret_values: { password: PASSWORD } });
  });

  it("shows a stored CA certificate's fingerprints, replaces it or removes it", async () => {
    const pem =
      "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQ2E=\n-----END CERTIFICATE-----\n";
    const { user, server } = renderEdit(
      { ...MANAGING, settings: { user: "loader", ca_certificate: ["sha256:ab12", "sha256:cd34"] } },
      { [UPDATE]: saved() },
    );
    expect(await screen.findByText("sha256:ab12")).toBeInTheDocument();
    expect(screen.getByText("sha256:cd34")).toBeInTheDocument();
    const file = screen.getByLabelText("ca_certificate (optional)");
    expect(file).toHaveAccessibleDescription(
      "Choose a PEM file (.pem, .crt or .cer) to replace it. Save sends its text; it is never shown.",
    );

    await user.click(screen.getByRole("button", { name: "Remove the CA certificate" }));
    expect(screen.getByText("Save removes the CA certificate.")).toBeInTheDocument();
    expect(screen.queryByText("sha256:ab12")).not.toBeInTheDocument();
    expect(file).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Keep the stored CA certificate" }));
    expect(screen.getByText("sha256:ab12")).toBeInTheDocument();
    expect(file).toHaveFocus();

    await user.upload(file, new File([pem], "ca.pem"));
    expect(await screen.findByText("A CA certificate is read; Save sends it.")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("MIIBszCC");
    // A file refused after it drops the file read, back to the stored one.
    await user.upload(file, new File(["x".repeat(65_537)], "huge.pem"));
    expect(await screen.findByText("A CA certificate file holds at most 64 KiB.")).toBeVisible();
    expect(screen.queryByText("A CA certificate is read; Save sends it.")).not.toBeInTheDocument();
    expect(screen.getByText("sha256:ab12")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Remove the CA certificate" }));
    // A file refused after Remove keeps the Remove.
    await user.upload(file, new File(["x".repeat(65_537)], "huge.pem"));
    expect(screen.getByText("Save removes the CA certificate.")).toBeInTheDocument();
    // Without the CA certificate the secret could go to another server: its values are asked.
    expect(screen.getByRole("radio", { name: "New values" })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: "Keep crm-password" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(updateSent(server)).toEqual({ settings: { ca_certificate: null } });
  });

  it.each([
    ["without", ["test", "update", "delete"]],
    ["with", ["test", "update", "delete", "name_secret"]],
  ] as const)(
    "refuses here a move of a tcp secret without new keys, %s the right to manage secrets",
    async (_, actions) => {
      const tcp = aConnection({
        kind: "tcp",
        address: { host: "mq.internal", port: 5672 },
        settings: {},
        secret: "mq-keys",
        actions,
      });
      const { user, server } = renderEdit(tcp);
      await changeHost(user, "mq2.internal");
      expect(screen.getByRole("radio", { name: "New values" })).toBeChecked();
      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "This change could send mq-keys somewhere new; give its values again.",
      );
      expect(writes(server)).toEqual([]);
    },
  );

  it("without the right to edit says who may, links back and shows no form", async () => {
    renderEdit({ ...STORED, actions: ["test"] });

    expect(
      await screen.findByText(
        "You may not edit connections in prod. Ask an administrator for MANAGE_CONNECTION there.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to crm" })).toHaveAttribute(
      "href",
      "/connections/prod/crm",
    );
    expect(screen.queryByRole("textbox", { name: "host" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
    expect(screen.queryByText(/You may not manage secrets/)).not.toBeInTheDocument();
  });

  it("nothing to save sends nothing", async () => {
    const { user, server } = renderEdit();
    await user.click(await screen.findByRole("button", { name: "Save" }));

    expect(screen.getByText("Nothing to save.")).toHaveAttribute("role", "status");
    expect(writes(server)).toEqual([]);
  });

  it("asks for a passkey touch and sends again", async () => {
    const webauthn = fakeWebAuthn();
    const { user, server } = renderEdit(STORED, { ...STEP_UP, [UPDATE]: saved(true) });
    await user.click(await screen.findByRole("radio", { name: "Stop using a secret" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(webauthn.get).toHaveBeenCalledTimes(1);
    expect(writes(server)).toEqual([
      UPDATE,
      "POST /api/v1/sign-in/step-up/options",
      "POST /api/v1/sign-in/step-up",
      UPDATE,
    ]);
    expect(
      server.sent.filter((request) => request.method === "PATCH").map(({ body }) => body),
    ).toEqual([{ clear: ["secret"] }, { clear: ["secret"] }]);
  });

  it("after the save the page says saved and the last test is stale", async () => {
    let reads = 0;
    const { user } = renderEdit(STORED, {
      [UPDATE]: saved(),
      // Edit reads the connection as stored; the page behind reads it as saved.
      [`GET ${CRM}`]: () => {
        reads += 1;
        return {
          status: 200,
          body: reads === 1 ? STORED : { ...STORED, updated_at: "2026-11-03T10:00:00Z" },
        };
      },
    });
    const field = await screen.findByRole("textbox", { name: "user" });
    await user.clear(field);
    await user.type(field, "etl");
    await user.click(screen.getByRole("button", { name: "Save" }));

    const note = await screen.findByText("Saved crm.");
    expect(note).toHaveAttribute("role", "status");
    expect(screen.getByTestId("where")).toHaveTextContent("/connections/prod/crm");
    await waitFor(() => {
      expect(note).toHaveFocus();
    });
    expect(
      await screen.findByText("Tested before the last change; test it again."),
    ).toBeInTheDocument();
  });
});

const SENTINEL = "s3cr3t-sentinel";

/**
 * Says where the sentinel is outside the request bodies: the page's HTML as it is (text and
 * every attribute, an input's `value` attribute included), the address, the storages and the
 * console. A still-open input's live value is not in the HTML.
 *
 * @param spies - The console spies.
 * @returns The places found.
 */
function whereIsTheSentinel(
  spies: readonly { readonly mock: { readonly calls: readonly unknown[] } }[],
): string[] {
  const found: string[] = [];
  if (document.documentElement.outerHTML.includes(SENTINEL)) found.push("html");
  if (document.body.textContent.includes(SENTINEL)) found.push("text");
  for (const element of document.querySelectorAll("*")) {
    for (const attribute of element.attributes) {
      if (attribute.value.includes(SENTINEL)) found.push(`attribute ${attribute.name}`);
    }
  }
  if (window.location.href.includes(SENTINEL)) found.push("address");
  if (screen.getByTestId("where").textContent.includes(SENTINEL)) found.push("route");
  for (const storage of [window.localStorage, window.sessionStorage]) {
    for (let index = 0; index < storage.length; index += 1) {
      const key = storage.key(index) ?? "";
      if (`${key}${storage.getItem(key) ?? ""}`.includes(SENTINEL)) found.push("storage");
    }
  }
  for (const spy of spies) {
    if (JSON.stringify(spy.mock.calls).includes(SENTINEL)) found.push("console");
  }
  return found;
}

/**
 * Spies on the console.
 *
 * @returns The spies.
 */
function consoleSpies(): { readonly mock: { readonly calls: readonly unknown[] } }[] {
  return (["log", "info", "warn", "error", "debug"] as const).map((level) =>
    vi.spyOn(console, level),
  );
}

/**
 * A write refused with a 422 until `refuse` is false, then answered as `ok`.
 *
 * @param ok - The answer once accepted.
 * @returns The route and the switch.
 */
function refusedFirst(ok: FakeRoute): { route: FakeRoute; accept: () => void } {
  let refuse = true;
  return {
    route: (request) =>
      refuse
        ? { status: 422, body: { code: "invalid", detail: "address.host is not valid." } }
        : typeof ok === "function"
          ? ok(request)
          : ok,
    accept: () => {
      refuse = false;
    },
  };
}

/**
 * The requests that carry the sentinel; none of them in its path or headers.
 *
 * @param server - The fake server.
 * @returns Each one as `METHOD path`.
 */
function carryingSentinel(server: FakeServer): string[] {
  const carrying = server.sent.filter((request) => JSON.stringify(request).includes(SENTINEL));
  for (const request of carrying) {
    expect(request.path).not.toContain(SENTINEL);
    expect(JSON.stringify(request.headers)).not.toContain(SENTINEL);
  }
  return carrying.map((request) => `${request.method} ${request.path}`);
}

describe("ConnectionForm, a secret value never leaves its field", () => {
  it("on Add, after a refused save and after a successful one", async () => {
    const spies = consoleSpies();
    const write = refusedFirst(created());
    const { user, server } = renderAdd(MANAGER, {
      "POST /api/v1/environments/dev/connections": write.route,
    });
    await user.type(await screen.findByRole("textbox", { name: "Name" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "host" }), "db.example.org");
    await user.type(screen.getByRole("textbox", { name: "database" }), "crm");
    await user.type(screen.getByRole("textbox", { name: "user" }), "loader");
    const password = screen.getByLabelText("password");
    expect(password).toHaveAttribute("data-1p-ignore");
    expect(password).toHaveAttribute("data-lpignore", "true");
    expect(password).not.toHaveAttribute("name");
    await user.type(password, SENTINEL);
    expect(whereIsTheSentinel(spies)).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("address.host is not valid.");
    expect(screen.getByLabelText("password")).toHaveValue(SENTINEL);
    expect(whereIsTheSentinel(spies)).toEqual([]);

    write.accept();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("button", { name: "Test now" })).toBeInTheDocument();
    expect(whereIsTheSentinel(spies)).toEqual([]);
    expect(carryingSentinel(server)).toEqual([
      "POST /api/v1/environments/dev/connections",
      "POST /api/v1/environments/dev/connections",
    ]);
    expect(server.sent.findLast((request) => request.method !== "GET")?.body).toMatchObject({
      secret_values: { password: SENTINEL },
    });
  });

  it("for the keys of a tcp connection", async () => {
    const spies = consoleSpies();
    const write = refusedFirst(created());
    const { user, server } = renderAdd(MANAGER, {
      "POST /api/v1/environments/dev/connections": write.route,
    });
    const kinds = await screen.findByRole("radiogroup", { name: "Kind" });
    await user.click(within(kinds).getByRole("radio", { name: "TCP" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "ledger");
    await user.type(screen.getByRole("textbox", { name: "host" }), "ledger.internal");
    await user.type(screen.getByRole("textbox", { name: "port" }), "7000");
    await user.click(screen.getByRole("button", { name: "Add a key" }));
    await user.type(screen.getByRole("textbox", { name: "Key 1 name" }), "api_user");
    await user.type(screen.getByLabelText("Key 1 value"), `${SENTINEL}-user`);
    await user.click(screen.getByRole("button", { name: "Add a key" }));
    await user.type(screen.getByRole("textbox", { name: "Key 2 name" }), "api_key");
    await user.type(screen.getByLabelText("Key 2 value"), SENTINEL);
    expect(whereIsTheSentinel(spies)).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("address.host is not valid.");
    expect(screen.getByLabelText("Key 2 value")).toHaveValue(SENTINEL);
    expect(whereIsTheSentinel(spies)).toEqual([]);

    write.accept();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("button", { name: "Test now" })).toBeInTheDocument();
    expect(whereIsTheSentinel(spies)).toEqual([]);
    expect(carryingSentinel(server)).toHaveLength(2);
    expect(server.sent.findLast((request) => request.method !== "GET")?.body).toMatchObject({
      secret_values: { api_user: `${SENTINEL}-user`, api_key: SENTINEL },
    });
  }, 15_000);

  it("for a key read from a file", async () => {
    const spies = consoleSpies();
    const write = refusedFirst(created());
    const { user, server } = renderAdd(MANAGER, {
      "POST /api/v1/environments/dev/connections": write.route,
    });
    const kinds = await screen.findByRole("radiogroup", { name: "Kind" });
    await user.click(within(kinds).getByRole("radio", { name: "Google Cloud Storage" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "events");
    await user.type(screen.getByRole("textbox", { name: "bucket" }), "lakana-events");
    const key = `{"type": "service_account", "private_key": "${SENTINEL}"}`;
    await user.upload(
      screen.getByLabelText("Read the key from a file…"),
      new File([key], "key.json"),
    );
    await waitFor(() => {
      expect(screen.getByLabelText("service_account_json")).toHaveValue(key);
    });
    expect(whereIsTheSentinel(spies)).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("address.host is not valid.");
    expect(screen.getByLabelText("service_account_json")).toHaveValue(key);
    expect(whereIsTheSentinel(spies)).toEqual([]);

    write.accept();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("button", { name: "Test now" })).toBeInTheDocument();
    expect(whereIsTheSentinel(spies)).toEqual([]);
    expect(carryingSentinel(server)).toHaveLength(2);
    expect(server.sent.findLast((request) => request.method !== "GET")?.body).toMatchObject({
      secret_values: { service_account_json: key },
    });
  });

  it("on Edit, after a refused save and after a successful one", async () => {
    const spies = consoleSpies();
    const write = refusedFirst(saved());
    const { user, server } = renderEdit(STORED, { [UPDATE]: write.route });
    await user.click(await screen.findByRole("radio", { name: "New values" }));
    await user.type(screen.getByLabelText("password"), SENTINEL);
    expect(whereIsTheSentinel(spies)).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("address.host is not valid.");
    expect(screen.getByLabelText("password")).toHaveValue(SENTINEL);
    expect(whereIsTheSentinel(spies)).toEqual([]);

    write.accept();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved crm.")).toBeInTheDocument();
    expect(whereIsTheSentinel(spies)).toEqual([]);
    expect(carryingSentinel(server)).toEqual([UPDATE, UPDATE]);
    expect(server.sent.findLast((request) => request.method !== "GET")?.body).toEqual({
      secret_values: { password: SENTINEL },
    });
  });
});
