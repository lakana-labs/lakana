import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SourceText } from "./SourceText";

const SQL = "-- grain: one row per sale\nSELECT * FROM silver.sales\n";

describe("SourceText", () => {
  // jsdom lays nothing out and has no scrollIntoView; the spy records what was scrolled to.
  const scrolled = vi.fn();
  beforeEach(() => {
    scrolled.mockClear();
    Element.prototype.scrollIntoView = scrolled;
  });
  afterEach(() => {
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  });

  it("names its region as the caller says and marks the line given", () => {
    render(<SourceText content={SQL} label="The SQL" line={2} />);

    const region = screen.getByRole("region", { name: "The SQL" });
    expect(region).toHaveAttribute("tabindex", "0");
    const marks = region.querySelectorAll("mark");
    expect(marks).toHaveLength(1);
    expect(marks[0]).toHaveTextContent("SELECT * FROM silver.sales");
    expect(scrolled.mock.contexts).toEqual([marks[0]]);
    // Two lines, each numbered for the eye only: the trailing newline makes no third.
    expect(region.querySelectorAll(".line-number")).toHaveLength(2);
  });

  it("marks no line when none is given", () => {
    const { unmount } = render(<SourceText content={SQL} label="The SQL" />);

    const region = screen.getByRole("region", { name: "The SQL" });
    expect(region.querySelector("mark")).toBeNull();
    expect(within(region).getByText("SELECT * FROM silver.sales")).toBeInTheDocument();
    unmount();

    render(<SourceText content={SQL} label="The SQL" line={null} />);
    expect(screen.getByRole("region", { name: "The SQL" }).querySelector("mark")).toBeNull();
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("marks a hidden character in the text", () => {
    render(<SourceText content={"SELECT 'a‮b'"} label="The SQL" />);

    expect(screen.getByRole("region", { name: "The SQL" })).toHaveTextContent("U+202E");
  });
});
