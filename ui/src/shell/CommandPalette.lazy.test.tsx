import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ENVIRONMENTS } from "../test/jobs";
import { renderShell } from "../test/render";
import { aTableHit, kindsOf } from "../test/search";

/** How often the search module was evaluated: the factory runs on its first `import()`. */
const loaded = vi.hoisted(() => ({ count: 0 }));

vi.mock("../search/paletteSearch", async (importOriginal) => {
  loaded.count += 1;
  return importOriginal();
});

describe("CommandPalette's search code", () => {
  it("loads only with the first text of two characters", async () => {
    const { user, server } = renderShell("/?env=prod", {
      routes: {
        "GET /api/v1/environments": { status: 200, body: ENVIRONMENTS },
        "GET /api/v1/environments/prod/search/kinds": {
          status: 200,
          body: kindsOf({ table: { count: 1, results: [aTableHit()] } }),
        },
      },
    });
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(loaded.count).toBe(0);

    await user.keyboard("{Control>}k{/Control}");
    await screen.findByRole("menu");
    await user.keyboard("s");
    await new Promise((resolve) => setTimeout(resolve, 450));
    expect(loaded.count).toBe(0);
    expect(server.sent.some((r) => r.path.includes("/search/kinds"))).toBe(false);

    await user.keyboard("t");
    await screen.findByRole("group", { name: "Tables" });
    expect(loaded.count).toBe(1);
  });
});
