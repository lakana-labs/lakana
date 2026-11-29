import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderShell } from "../test/render";

describe("TokenExpiryNote", () => {
  it("names each own token that stops working within seven days, with the next step", async () => {
    renderShell("/", {
      me: {
        expiringTokens: [
          { key_id: "k7", name: "laptop", expires_at: "2026-12-03T09:00:00Z" },
          { key_id: "k8", name: "nightly‮export", expires_at: "2026-12-04T09:00:00Z" },
        ],
      },
    });

    const region = await screen.findByRole("region", { name: "API tokens that end soon" });
    const items = within(region).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent(
      /^Your API token laptop stops working on .*2026.*\. Create a new one under API tokens and use it instead\.$/,
    );
    expect(items[1]).toHaveTextContent(/nightlyU\+202Eexport/);
    expect(within(items[0] as HTMLElement).getByRole("link", { name: "API tokens" })).toHaveAttribute(
      "href",
      "/account",
    );
  });

  it("shows nothing without such a token", async () => {
    renderShell("/");
    expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "API tokens that end soon" })).toBeNull();
  });
});
