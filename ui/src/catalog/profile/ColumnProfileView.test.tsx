import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ColumnProfileOut } from "../../api/profiles";
import { ColumnProfileView } from "./ColumnProfileView";

/**
 * A profiled column, with some fields changed.
 *
 * @param overrides - The fields that differ.
 * @returns The column.
 */
function column(overrides: Partial<ColumnProfileOut> = {}): ColumnProfileOut {
  return {
    name: "amount",
    kind: "number",
    rows: 1200,
    nulls: 12,
    counts_only: false,
    quantiles: Array.from({ length: 101 }, (_, index) => index * 1.5),
    mean: 74.25,
    top: null,
    other: null,
    distinct: 800,
    values_hidden: false,
    ...overrides,
  };
}

/**
 * The facts of the view, as term and answer.
 *
 * @param container - The view.
 * @returns One pair per fact.
 */
function facts(container: HTMLElement): string[][] {
  return [...container.querySelectorAll("dt")].map((term) => [
    term.textContent,
    term.nextElementSibling?.textContent ?? "",
  ]);
}

/**
 * The rows of a table, as cell texts.
 *
 * @param table - The table.
 * @returns One array per body row.
 */
function cells(table: HTMLElement): string[][] {
  return [...table.querySelectorAll("tbody tr")].map((row) =>
    [...row.querySelectorAll("td, th")].map((cell) => cell.textContent),
  );
}

describe("ColumnProfileView", () => {
  it("shows a number column with its mean and deciles", () => {
    const { container } = render(<ColumnProfileView column={column()} sampled={1_000_000} />);

    expect(facts(container)).toEqual([
      ["Kind", "Number"],
      ["Rows", "1,200"],
      ["Empty", "12 (1.0 %)"],
      ["Distinct values", "About 800"],
      ["Mean", "74.25"],
    ]);
    expect(screen.getByText("Values from a sample of 1,000,000 rows.")).toBeVisible();
    const table = screen.getByRole("table", { name: "Deciles" });
    expect(cells(table)).toEqual([
      ["p0", "0"],
      ["p10", "15"],
      ["p20", "30"],
      ["p30", "45"],
      ["p40", "60"],
      ["p50", "75"],
      ["p60", "90"],
      ["p70", "105"],
      ["p80", "120"],
      ["p90", "135"],
      ["p100", "150"],
    ]);
    expect(within(table).getAllByRole("cell")[1]).toHaveClass("number");
    expect(screen.queryByRole("table", { name: "Most common values" })).toBeNull();
  });

  it("writes a date column's mean and deciles as dates", () => {
    render(
      <ColumnProfileView
        column={column({ kind: "date", quantiles: Array(101).fill(19_700), mean: 19_700 })}
        sampled={null}
      />,
    );

    expect(screen.queryByText(/sample/)).toBeNull();
    expect(screen.getAllByText("Dec 9, 2023")).toHaveLength(12);
  });

  it("shows a category's top values with their shares and the rest as Other", () => {
    const { container } = render(
      <ColumnProfileView
        column={column({
          name: "country",
          kind: "category",
          nulls: 0,
          quantiles: null,
          mean: null,
          top: [
            { value: "SE", count: 600 },
            { value: "NO‮", count: 300 },
          ],
          other: 100,
          distinct: 14,
        })}
        sampled={null}
      />,
    );

    expect(facts(container)).toEqual([
      ["Kind", "Category"],
      ["Rows", "1,200"],
      ["Empty", "0 (0.0 %)"],
      ["Distinct values", "About 14"],
    ]);
    expect(cells(screen.getByRole("table", { name: "Most common values" }))).toEqual([
      ["SE", "600", "60.0 %"],
      ["NOU+202E", "300", "30.0 %"],
      ["Other", "100", "10.0 %"],
    ]);
    expect(screen.queryByRole("table", { name: "Deciles" })).toBeNull();
  });

  it("shows only counts for a column a policy restricted", () => {
    const { container } = render(
      <ColumnProfileView
        column={column({
          counts_only: true,
          quantiles: null,
          mean: null,
          distinct: null,
        })}
        sampled={null}
      />,
    );

    expect(facts(container)).toEqual([
      ["Kind", "Number"],
      ["Rows", "1,200"],
      ["Empty", "12 (1.0 %)"],
    ]);
    expect(screen.getByText("A policy restricted this column when it was profiled.")).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("shows no value at all when a mask or row filter hides them", () => {
    const { container } = render(
      <ColumnProfileView
        // A server that sent values anyway: the view still shows none.
        column={column({ values_hidden: true, nulls: null })}
        sampled={1_000_000}
      />,
    );

    expect(facts(container)).toEqual([
      ["Kind", "Number"],
      ["Rows", "1,200"],
    ]);
    expect(screen.getByText("Hidden by a column mask or row filter.")).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
    expect(container).not.toHaveTextContent("74.25");
    expect(container).not.toHaveTextContent("sample");
  });

  it("says when a column has no values to show", () => {
    const { container } = render(
      <ColumnProfileView
        column={column({ nulls: 1200, quantiles: null, mean: null, distinct: 0 })}
        sampled={null}
      />,
    );

    expect(facts(container)).toEqual([
      ["Kind", "Number"],
      ["Rows", "1,200"],
      ["Empty", "1,200 (100.0 %)"],
      ["Distinct values", "About 0"],
    ]);
    expect(
      screen.getByText("No values to show: the rows are all empty, or none holds a finite value."),
    ).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("says that a column of another type keeps its counts only", () => {
    const { container } = render(
      <ColumnProfileView
        column={column({ kind: "other", nulls: 0, quantiles: null, mean: null, distinct: null })}
        sampled={null}
      />,
    );

    expect(facts(container)).toEqual([
      ["Kind", "Other"],
      ["Rows", "1,200"],
      ["Empty", "0 (0.0 %)"],
    ]);
    expect(
      screen.getByText("A profile keeps only the counts of a column of this type."),
    ).toBeVisible();
    expect(screen.queryByText(/No values to show/)).toBeNull();
  });

  it("gives an empty column no share of empty rows", () => {
    const { container } = render(
      <ColumnProfileView
        column={column({ rows: 0, nulls: 0, quantiles: [], mean: null, top: [], distinct: null })}
        sampled={null}
      />,
    );

    expect(facts(container)).toEqual([
      ["Kind", "Number"],
      ["Rows", "0"],
      ["Empty", "0 (0.0 %)"],
    ]);
    expect(screen.queryByRole("table")).toBeNull();
  });
});
