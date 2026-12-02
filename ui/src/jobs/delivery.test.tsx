import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { aNotification } from "../test/jobs";
import { DeliveryState, deliveryKind } from "./delivery";

describe("deliveryKind", () => {
  it("is succeeded for a delivered message", () => {
    expect(
      deliveryKind({ state: "delivered", attempts: 1, last_result: "the server answered 204" }),
    ).toBe("succeeded");
  });

  it("is failed for a delivery that gave up", () => {
    expect(deliveryKind({ state: "failed", attempts: 5, last_result: "timeout" })).toBe("failed");
  });

  it("is queued for a delivery no worker has tried yet", () => {
    expect(deliveryKind({ state: "pending", attempts: 0, last_result: null })).toBe("queued");
  });

  it("is running for a delivery that is being tried", () => {
    expect(
      deliveryKind({ state: "pending", attempts: 2, last_result: "the server answered 503" }),
    ).toBe("running");
    expect(deliveryKind({ state: "pending", attempts: 1, last_result: null })).toBe("running");
  });
});

describe("DeliveryState", () => {
  it.each([
    [aNotification({ state: "delivered", attempts: 1 }), "Delivered", "pill-ok"],
    [aNotification({ state: "failed", attempts: 5 }), "Failed", "pill-bad"],
    [aNotification({ state: "pending", attempts: 0 }), "Queued", "pill-neutral"],
    [
      aNotification({ state: "pending", attempts: 2, last_result: "the server answered 503" }),
      "Retrying",
      "pill-accent",
    ],
    [aNotification({ state: "pending", attempts: 1, last_result: null }), "Sending", "pill-accent"],
  ])("names %o in words with its glyph", (notification, word, tone) => {
    render(<DeliveryState notification={notification} />);

    const label = screen.getByText(word);
    expect(label.closest(".pill")).toHaveClass(tone);
    expect(label.closest(".pill")?.querySelector("svg")).not.toBeNull();
  });
});
