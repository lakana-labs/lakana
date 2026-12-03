import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JSX } from "react";
import { createMemoryRouter, Link, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import { dialogSearch, useAddressDialog, useDialogLink } from "./addressDialog";

/**
 * A page with one link that opens the dialog of `x`, a button that closes it once and one that
 * closes it twice in a row.
 *
 * @returns The page.
 */
function Probe(): JSX.Element {
  const { asked, close } = useAddressDialog("d");
  const link = useDialogLink("d", "x");
  return (
    <>
      <Link {...link}>Open x</Link>
      <p data-testid="asked">{asked}</p>
      <button type="button" onClick={close}>
        Close
      </button>
      <button
        type="button"
        onClick={() => {
          close();
          close();
        }}
      >
        Close twice
      </button>
    </>
  );
}

/**
 * Renders the probe at the given entries, the last one current.
 *
 * @param entries - The history's entries.
 * @returns The router.
 */
function renderAt(entries: (string | { pathname: string; search: string; state: unknown })[]) {
  const router = createMemoryRouter([{ path: "*", element: <Probe /> }], {
    initialEntries: entries,
    initialIndex: entries.length - 1,
  });
  render(<RouterProvider router={router} />);
  return { router, user: userEvent.setup() };
}

describe("dialogSearch", () => {
  it("sets and drops the dialog's key and keeps the others", () => {
    expect(dialogSearch("?up=2", "d", "a b")).toBe("?up=2&d=a+b");
    expect(dialogSearch("?up=2&d=x", "d", null)).toBe("?up=2");
    expect(dialogSearch("?d=x", "d", null)).toBe("");
  });
});

describe("useAddressDialog", () => {
  it("goes back only once when it is closed twice in a row", async () => {
    const { router, user } = renderAt([
      "/start",
      "/page",
      { pathname: "/page", search: "?d=x", state: { dialogOpened: "d" } },
    ]);

    await user.click(screen.getByRole("button", { name: "Close twice" }));

    expect(router.state.location.pathname).toBe("/page");
    expect(router.state.location.search).toBe("");
  });

  it("drops the key once when a dialog the address opened is closed twice", async () => {
    const { router, user } = renderAt(["/start", "/page?d=x&up=2"]);

    await user.click(screen.getByRole("button", { name: "Close twice" }));

    expect(router.state.location.pathname).toBe("/page");
    expect(router.state.location.search).toBe("?up=2");
    expect(router.state.historyAction).toBe("REPLACE");
  });

  it("closes again after it opened again", async () => {
    const { router, user } = renderAt(["/page?d=x"]);
    await user.click(screen.getByRole("button", { name: "Close" }));
    await act(async () => {
      await router.navigate("/page?d=x");
    });

    await user.click(screen.getByRole("button", { name: "Close" }));

    expect(router.state.location.search).toBe("");
  });

  it("does nothing when no dialog is open", async () => {
    const { router, user } = renderAt(["/start", "/page?up=2"]);

    await user.click(screen.getByRole("button", { name: "Close" }));

    expect(router.state.location.search).toBe("?up=2");
    expect(router.state.historyAction).toBe("POP");
  });

  it("puts the focus on the link of the dialog's value after a shared link's dialog closes", async () => {
    const { user } = renderAt(["/page?d=x"]);

    await user.click(screen.getByRole("button", { name: "Close" }));

    expect(document.querySelector('[data-opens="d=x"]')).toHaveFocus();
  });
});
