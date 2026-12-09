import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import type { SearchHitOut } from "../api/search";
import { aColumnHit, aPersonHit, aRunHit, aTableHit, aTermHit } from "../test/search";
import { HitText } from "./HitText";
import "./searchStrings";

const NOW = Date.parse("2026-12-03T04:00:04Z");

/**
 * Shows a hit.
 *
 * @param hit - The hit.
 * @param more - Other properties.
 * @param more.compact - Whether to show both parts on one line.
 * @param more.to - Where the title leads.
 * @returns The rendered container.
 */
function show(
  hit: SearchHitOut,
  more: { compact?: boolean; to?: string | null } = {},
): HTMLElement {
  return render(
    <MemoryRouter>
      <HitText environment="prod" hit={hit} now={NOW} {...more} />
    </MemoryRouter>,
  ).container;
}

describe("HitText", () => {
  it.each([
    ["table", aTableHit(), "gold.station_ranking", "prod"],
    ["column", aColumnHit(), "station_id", "gold.station_ranking"],
    ["run", aRunHit(), "nightly_ranking", "Succeeded"],
    [
      "service account",
      aPersonHit({ principal_type: "SERVICE_ACCOUNT" }),
      "ada.berg",
      "Service account",
    ],
    ["person", aPersonHit(), "ada.berg", "Person"],
    ["term", aTermHit({ matched: "name" }), "net_revenue", "sales-project"],
  ])("shows a %s's title and context", (_kind, hit, title, context) => {
    const container = show(hit);

    expect(container.querySelector(".hit-title")).toHaveTextContent(title);
    expect(container.querySelector(".second")).toHaveTextContent(context);
  });

  it("names a run by its job, else its repository, then the start of its id", () => {
    const withJob = show(aRunHit());
    expect(withJob.querySelector(".hit-title")).toHaveTextContent("nightly_ranking");
    expect(withJob.querySelector(".hit-id")).toHaveTextContent("9d1e5c7a");
    expect(withJob.querySelector(".hit-id")).not.toHaveTextContent("9d1e5c7a-");
    cleanup();

    const withRepository = show(aRunHit({ job: null, matched: "repository" }));
    expect(withRepository.querySelector(".hit-title")).toHaveTextContent("sales-project");
    cleanup();

    const withId = show(aRunHit({ job: null, repository: null, matched: "id" }));
    expect(withId.querySelector(".hit-title")).toHaveTextContent("9d1e5c7a");
    expect(withId.querySelector(".hit-id")).toBeNull();
  });

  it("falls back to the hit's name where a field of its kind is missing", () => {
    const container = show(aTableHit({ namespace: null, table: null, name: "gold.x" }));

    expect(container.querySelector(".hit-title")).toHaveTextContent("gold.x");
  });

  it("falls back to the hit's name where a run, a column or a term lacks its own field", () => {
    expect(
      show(
        aRunHit({ run_id: null, job: null, repository: null, name: "abcdef0123" }),
      ).querySelector(".hit-title"),
    ).toHaveTextContent("abcdef01");
    cleanup();
    expect(show(aColumnHit({ table: null })).querySelector(".hit-title")).toHaveTextContent(
      "station_id",
    );
    expect(show(aColumnHit({ table: null })).querySelector(".second")).toHaveTextContent(/^$/);
    cleanup();
    expect(
      show(
        aTermHit({ term: null, name: "x_key", repository: null, matched: "name" }),
      ).querySelector(".hit-title"),
    ).toHaveTextContent("x_key");
    cleanup();
    expect(
      show(aTableHit({ table: null, name: "gold.y" })).querySelector(".hit-title"),
    ).toHaveTextContent("gold.y");
    cleanup();
    expect(
      show(aColumnHit({ matched: "term", snippet: "S", term: null })).querySelector(".second"),
    ).toHaveTextContent("by the glossary term gold.station_ranking.station_id: S");
  });

  it("shows a translated match without a language when the hit names none", () => {
    const container = show(
      aTableHit({ matched: "label", snippet: "Rang", translated: true, language: null }),
    );

    expect(container.querySelector(".second")).toHaveTextContent(/in its label: Rang$/);
  });

  it("shows no run state for a run without one", () => {
    const container = show(aRunHit({ status: null, started_at: null }));

    expect(container.querySelector(".status-label")).toBeNull();
    expect(container.querySelector(".second")).toHaveTextContent(/^$/);
    cleanup();

    // A status this interface does not know is the other state, named by its code (#964).
    const unknown = show(aRunHit({ status: "paused" }));
    expect(unknown.querySelector(".status-label")).toHaveTextContent("paused");
    expect(unknown.querySelector(".status-glyph-other")).not.toBeNull();
    expect(unknown.querySelector(".second")).toHaveTextContent("2 hours ago");
  });

  it.each([
    ["label", "in its label: Total rank"],
    ["description", "in its description: Total rank"],
    ["grain", "in its grain: Total rank"],
    ["measure", "in a measure: Total rank"],
    ["synonym", "synonym: Total rank"],
    ["definition", "in its definition: Total rank"],
  ] as const)("says what matched: %s", (matched, words) => {
    const container = show(aTableHit({ matched, snippet: "Total rank" }));

    expect(container.querySelector(".second")).toHaveTextContent(words);
  });

  it("names the glossary term that matched", () => {
    const container = show(aColumnHit({ matched: "term", snippet: "Sales", term: "net_revenue" }));

    expect(container.querySelector(".second")).toHaveTextContent(
      "by the glossary term net_revenue: Sales",
    );
  });

  it("says nothing more when the name, id, job or repository matched", () => {
    const container = show(aRunHit({ matched: "job", snippet: "nightly" }));

    expect(container.querySelector(".second")).not.toHaveTextContent("nightly_ranking · ");
    expect(container.querySelector(".second")).not.toHaveTextContent("in its");
  });

  it("shows an unknown field's snippet alone", () => {
    const hit = aTableHit({ snippet: "Total rank" });
    const container = show({ ...hit, matched: "tag" as SearchHitOut["matched"] });

    expect(container.querySelector(".second")).toHaveTextContent("Total rank");
  });

  it("shows nothing about the match when it has no snippet", () => {
    const container = show(aTableHit({ matched: "label", snippet: null }));

    expect(container.querySelector(".second")).toHaveTextContent(/^prod$/);
  });

  it("names the language of a translated match", () => {
    const container = show(
      aTableHit({ matched: "label", snippet: "Rangliste", language: "de", translated: true }),
    );

    expect(container.querySelector(".second")).toHaveTextContent(
      "in its label: Rangliste (German)",
    );
  });

  it("shows a run's state and age, and no age before it starts", () => {
    const started = show(aRunHit());
    expect(started.querySelector(".second")).toHaveTextContent("Succeeded");
    expect(started.querySelector(".second")).toHaveTextContent("2 hours ago");
    cleanup();

    const justNow = show(aRunHit({ started_at: "2026-12-03T04:00:00Z" }));
    expect(justNow.querySelector(".second")).toHaveTextContent("just now");
    cleanup();

    const waiting = show(aRunHit({ status: "queued", started_at: null }));
    expect(waiting.querySelector(".second")).toHaveTextContent("Queued");
    expect(waiting.querySelector(".second")).not.toHaveTextContent("ago");
    expect(waiting.querySelector(".second")).not.toHaveTextContent("just now");
  });

  it("marks hidden characters in a name and a snippet", () => {
    const container = show(
      aTableHit({
        namespace: "go‮ld",
        matched: "description",
        snippet: "rank​ing",
      }),
    );

    expect(container.querySelector(".hit-title")).toHaveTextContent("goU+202Eld");
    expect(container.querySelector(".second")).toHaveTextContent("rankU+200Bing");
  });

  it("opens through the title when given a place, and is plain text for none", () => {
    show(aTableHit(), { to: "/catalog/prod/gold/station_ranking" });
    expect(screen.getByRole("link", { name: "gold.station_ranking" })).toHaveClass("row-name");
    cleanup();

    const plain = show(aTableHit(), { to: null });
    expect(plain.querySelector("span.row-name")).toHaveTextContent("gold.station_ranking");
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("puts both parts on one line when compact", () => {
    const container = show(aTableHit(), { compact: true });

    expect(container.querySelector(".hit")).toHaveClass("hit-compact");
  });
});
