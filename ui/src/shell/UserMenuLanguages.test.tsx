import { screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { renderShell } from "../test/render";

// A second interface language, as when one ships: the menu offers the choice again.
vi.mock("../preferences/preferences", async (importOriginal) => {
  const original = await importOriginal<typeof import("../preferences/preferences")>();
  return { ...original, INTERFACE_LANGUAGES: ["en", "de"] };
});

describe("UserMenu with a second interface language", () => {
  it("offers the Language group with every interface language", async () => {
    const { user } = renderShell("/");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    await user.click(screen.getByRole("button", { name: "Signed in as admin" }));
    await screen.findByRole("menu", { name: "Preferences and account" });

    const language = screen.getByRole("group", { name: "Language" });
    const options = within(language).getAllByRole("menuitemradio");
    expect(options).toHaveLength(2);
    expect(within(language).getByRole("menuitemradio", { name: "English" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    await user.click(within(language).getByRole("menuitemradio", { name: "English" }));
    expect(document.documentElement.lang).toBe("en");
  });
});
