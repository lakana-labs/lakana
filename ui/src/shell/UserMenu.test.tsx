import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PREFERENCES_KEY } from "../preferences/preferences";
import { ApiError } from "../api";
import { renderShell } from "../test/render";
import { ADMIN_SESSION } from "../test/server";
import { signedIn } from "../test/session";

const root = document.documentElement;

afterEach(() => {
  root.removeAttribute("data-theme");
  root.removeAttribute("data-density");
});

/**
 * Reads the stored preferences.
 *
 * @param storage - The storage the shell was given.
 * @returns The parsed value.
 */
function stored(storage: Storage): unknown {
  return JSON.parse(storage.getItem(PREFERENCES_KEY) ?? "null");
}

/**
 * Renders the shell with a session and opens the user menu.
 *
 * @param session - The session value.
 * @returns The shell.
 */
async function openMenuWith(
  session: ReturnType<typeof signedIn>,
): Promise<ReturnType<typeof renderShell>> {
  const shell = renderShell("/", { session });
  await screen.findByRole("heading", { level: 1, name: "Home" });
  await shell.user.click(screen.getByRole("button", { name: "Signed in as admin" }));
  await screen.findByRole("menu", { name: "Preferences and account" });
  return shell;
}

/**
 * Renders the shell and opens the user menu.
 *
 * @returns The shell.
 */
async function openMenu(): Promise<ReturnType<typeof renderShell>> {
  const shell = renderShell("/");
  await screen.findByRole("heading", { level: 1, name: "Home" });
  await shell.user.click(screen.getByRole("button", { name: "Signed in as admin" }));
  await screen.findByRole("menu", { name: "Preferences and account" });
  return shell;
}

describe("UserMenu", () => {
  it("names nobody while the session is not read yet", async () => {
    renderShell("/", { session: signedIn({ session: undefined }) });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    expect(screen.getByRole("button", { name: "Signed in as" })).toBeInTheDocument();
  });

  it("marks a hidden character of the person's display name in the menu button", async () => {
    renderShell("/", {
      session: signedIn({ session: { ...ADMIN_SESSION, display_name: "Ad\u202Emin" } }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    const button = screen.getByRole("button", { name: "Signed in as AdU+202Emin" });
    expect(button.textContent).not.toMatch(/\u202E/u);
  });

  it("shows markup in the person's display name as text", async () => {
    const markup = "<strong>Ada</strong> <code>Lee</code>";
    renderShell("/", {
      session: signedIn({ session: { ...ADMIN_SESSION, display_name: markup } }),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });

    const button = screen.getByRole("button", { name: `Signed in as ${markup}` });
    expect(button.querySelector("strong, code")).toBeNull();
  });

  it("opens one's passkeys and sessions", async () => {
    const { user, router } = await openMenu();

    await user.click(screen.getByRole("menuitem", { name: "Passkeys and sessions" }));

    // The page is loaded on demand: the address changes once it arrived.
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/account");
    });
  });

  it("switches the theme and remembers it", async () => {
    const { user, storage } = await openMenu();
    expect(screen.getByRole("menuitemradio", { name: "System" })).toHaveAttribute(
      "aria-checked",
      "true",
    );

    await user.click(screen.getByRole("menuitemradio", { name: "Dark" }));

    expect(root.getAttribute("data-theme")).toBe("dark");
    expect(stored(storage)).toEqual({ theme: "dark", language: "en" });
    await user.click(screen.getByRole("button", { name: "Signed in as admin" }));
    expect(await screen.findByRole("menuitemradio", { name: "Dark" })).toHaveAttribute(
      "aria-checked",
      "true",
    );

    await user.click(screen.getByRole("menuitemradio", { name: "System" }));
    expect(root.hasAttribute("data-theme")).toBe(false);
  });

  it("offers no density: there is one, compact", async () => {
    await openMenu();

    expect(screen.queryByRole("group", { name: "Density" })).toBeNull();
    expect(screen.queryByRole("menuitemradio", { name: "Compact" })).toBeNull();
    expect(screen.queryByRole("menuitemradio", { name: "Roomy" })).toBeNull();
  });

  it("offers English as the only language", async () => {
    const { user } = await openMenu();

    const language = screen.getByRole("group", { name: "Language" });
    const options = within(language).getAllByRole("menuitemradio");
    expect(options.map((option) => option.textContent)).toEqual(["English"]);
    expect(options[0]).toHaveAttribute("aria-checked", "true");

    await user.click(screen.getByRole("menuitemradio", { name: "English" }));
    expect(root.lang).toBe("en");
  });

  it("starts from stored preferences", async () => {
    const shell = renderShell("/", {
      storage: storageWith('{"theme":"light","density":"compact"}'),
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(root.getAttribute("data-theme")).toBe("light");

    await shell.user.click(screen.getByRole("button", { name: "Signed in as admin" }));

    expect(await screen.findByRole("menuitemradio", { name: "Light" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(root.hasAttribute("data-density")).toBe(false);
  });

  it("shows the signed-in name in the user menu", async () => {
    renderShell("/");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    const button = screen.getByRole("button", { name: "Signed in as admin" });
    expect(button).toHaveTextContent("admin");
    expect(screen.queryByText(/Preview/)).not.toBeInTheDocument();
  });

  it("shows the display name when the person has one", async () => {
    renderShell("/", {
      session: signedIn({ session: { ...ADMIN_SESSION, display_name: "Kim Lee" } }),
    });

    expect(await screen.findByRole("button", { name: "Signed in as Kim Lee" })).toBeInTheDocument();
  });

  it("signs out, here or everywhere", async () => {
    const session = signedIn();
    const { user } = await openMenuWith(session);

    await user.click(screen.getByRole("menuitem", { name: "Sign out" }));
    expect(session.signOut).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "Signed in as admin" }));
    await user.click(await screen.findByRole("menuitem", { name: "Sign out everywhere" }));
    expect(session.signOutEverywhere).toHaveBeenCalledTimes(1);
  });

  it("shows initials in the menu's button without a picture", async () => {
    const { server } = renderShell("/");
    const button = await screen.findByRole("button", { name: "Signed in as admin" });

    expect(button.querySelector(".avatar")).toHaveTextContent("A");
    expect(button.querySelector("img")).toBeNull();
    // The initials are text, so an aria-label would no longer contain all of it (WCAG 2.5.3):
    // the name comes from the content, the initials hidden and "Signed in as" visually hidden.
    expect(button).not.toHaveAttribute("aria-label");
    expect(button.querySelector(".visually-hidden")).toHaveTextContent("Signed in as");
    expect(server.sent.some((request) => request.path.endsWith("/picture"))).toBe(false);
  });

  it("shows the picture in the user menu and on People", async () => {
    const { user } = renderShell("/", {
      me: { picture: "e1" },
      routes: {
        "GET /api/v1/principals/admin/picture": {
          status: 200,
          blob: new Blob(["webp"], { type: "image/webp" }),
        },
        "GET /api/v1/principals": {
          status: 200,
          body: [{ name: "admin", type: "USER", is_active: true, picture: "e1" }],
        },
      },
    });
    const button = await screen.findByRole("button", { name: "Signed in as admin" });
    await waitFor(() => {
      expect(button.querySelector("img")?.getAttribute("src")).toMatch(/^blob:/);
    });

    await user.click(screen.getByRole("link", { name: "Settings" }));
    await user.click(await screen.findByRole("link", { name: "People" }));

    const row = (await screen.findAllByRole("row"))[1] as HTMLElement;
    await waitFor(() => {
      expect(row.querySelector("img")?.getAttribute("src")).toBe(
        button.querySelector("img")?.getAttribute("src"),
      );
    });
  });

  it("opens the profile picture from the Account section", async () => {
    const { user } = await openMenu();

    await user.click(screen.getByRole("menuitem", { name: "Profile picture…" }));

    const dialog = await screen.findByRole("dialog", { name: "Profile picture" });
    expect(within(dialog).getByLabelText("Choose a picture")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("offers the language of table and column texts", async () => {
    const { user } = await openMenu();

    expect(
      screen.getByRole("menuitem", { name: "Language of table and column texts…" }),
    ).toBeVisible();
    await user.click(screen.getByRole("menuitem", { name: "Language of table and column texts…" }));

    expect(
      await screen.findByRole("dialog", { name: "Language of table and column texts" }),
    ).toBeInTheDocument();
  });

  it("loads nothing for it until the item is chosen", async () => {
    const { server } = await openMenu();

    expect(server.sent.some((request) => request.path.includes("/tables/languages"))).toBe(false);
  });

  it("says why signing out did not work", async () => {
    const session = signedIn({
      signOut: vi.fn(() =>
        Promise.reject(new ApiError(503, "Unavailable", "The server is busy; try again.")),
      ),
    });
    const { user } = await openMenuWith(session);

    await user.click(screen.getByRole("menuitem", { name: "Sign out" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Signing out did not work: The server is busy; try again.",
    );
  });
});

/**
 * A storage holding one stored preferences value.
 *
 * @param value - The raw stored text.
 * @returns The storage.
 */
function storageWith(value: string): Storage {
  const storage = window.sessionStorage;
  storage.clear();
  storage.setItem(PREFERENCES_KEY, value);
  return storage;
}
