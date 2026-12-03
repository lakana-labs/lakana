import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { TermLinks } from "./TermLinks";

describe("TermLinks", () => {
  it("links each term to its page", () => {
    const { container } = render(
      <MemoryRouter>
        <TermLinks
          environment="prod"
          terms={[
            { key: "net-revenue", name: "Net revenue" },
            { key: "sale", name: "Sale" },
          ]}
        />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "Net revenue" })).toHaveAttribute(
      "href",
      "/catalog/glossary/net-revenue?env=prod",
    );
    expect(screen.getByRole("link", { name: "Sale" })).toHaveAttribute(
      "href",
      "/catalog/glossary/sale?env=prod",
    );
    expect(container).toHaveTextContent("Net revenue, Sale");
  });

  it("renders nothing without terms", () => {
    const { container } = render(
      <MemoryRouter>
        <TermLinks environment="prod" terms={[]} />
      </MemoryRouter>,
    );

    expect(container).toBeEmptyDOMElement();
  });

  it("marks a hidden character in a name", () => {
    const { container } = render(
      <MemoryRouter>
        <TermLinks environment="prod" terms={[{ key: "sale", name: "Sa‮le" }]} />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link")).toHaveTextContent("SaU+202Ele");
    expect(container.textContent).not.toMatch(/‮/u);
  });
});
