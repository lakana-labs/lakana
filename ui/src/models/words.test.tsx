import { render, screen } from "@testing-library/react";
import i18next from "i18next";
import { describe, expect, it } from "vitest";

import { DriftState, FormatWord, PointerPill, RunsCodePill, shareText } from "./words";

const t = i18next.t.bind(i18next);

describe("the Models area's words", () => {
  it("writes shares in basis points as percentages", () => {
    expect(shareText(t, 1000)).toBe("10 %");
    expect(shareText(t, 125)).toBe("1.25 %");
    expect(shareText(t, 1)).toBe("0.01 %");
    expect(shareText(t, 10_000)).toBe("100 %");
  });

  it("names a pointer it does not know as sent", () => {
    const { container } = render(
      <>
        <PointerPill pointer="champion" />
        <PointerPill pointer="challenger" />
        <PointerPill pointer={"shadow‮"} />
      </>,
    );

    expect(screen.getByText("Champion")).toHaveClass("pill-neutral");
    expect(screen.getByText("Challenger")).toHaveClass("pill-neutral");
    expect(container.querySelector(".pill-accent")).toBeNull();
    const other = container.querySelectorAll(".pill")[2];
    expect(other).toHaveTextContent("shadowU+202E");
    expect(other?.querySelector(".status-glyph-other")).not.toBeNull();
  });

  it("words a format it knows and shows another as sent, with the glyph of an unknown state", () => {
    const { container } = render(
      <>
        <span data-testid="known">
          <FormatWord format="lightgbm" />
        </span>
        <span data-testid="other">
          <FormatWord format="onnx" />
        </span>
      </>,
    );

    expect(screen.getByTestId("known")).toHaveTextContent("LightGBM");
    expect(screen.getByTestId("known").querySelector(".status-label")).toBeNull();
    expect(screen.getByTestId("other")).toHaveTextContent("onnx");
    expect(container.querySelector("[data-testid=other] .status-glyph-other")).not.toBeNull();
  });

  it("warns of a version that runs code when loaded", () => {
    const { container } = render(<RunsCodePill />);

    expect(container.querySelector(".pill-warn")).toHaveTextContent("Runs code when loaded");
    expect(container.querySelector(".status-glyph-warning")).not.toBeNull();
  });

  it("words each drift state, and none for a model never scored", () => {
    const summary = {
      fired: 0,
      checked_at: "2026-12-11T05:00:00Z",
      run_id: null,
      version: 3,
    };
    const { container } = render(
      <>
        <DriftState summary={{ ...summary, state: "fired" }} />
        <DriftState summary={{ ...summary, state: "ok" }} />
        <DriftState summary={{ ...summary, state: "no_history" }} />
        <DriftState summary={null} />
      </>,
    );

    expect(screen.getByText("Needs a look").closest(".pill")).toHaveClass("pill-warn");
    expect(screen.getByText("Steady").closest(".pill")).toHaveClass("pill-ok");
    expect(screen.getByText("Not judged yet: too little history")).toHaveClass("pill-neutral");
    expect(screen.getByText("No results yet")).toHaveClass("pill-neutral");
    expect(container.querySelectorAll(".pill")).toHaveLength(4);
  });
});
