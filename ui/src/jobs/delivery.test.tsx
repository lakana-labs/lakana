import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { aNotification } from "../test/jobs";
import { DeliveryState, deliveryKind } from "./delivery";

describe("deliveryKind", () => {
  it("is succeeded for a delivered message", () => {
    expect(deliveryKind({ state: "delivered", attempts: 1 })).toBe("succeeded");
  });

  it("is failed for a delivery that gave up", () => {
    expect(deliveryKind({ state: "failed", attempts: 5 })).toBe("failed");
  });

  it("is queued for a delivery no worker has tried yet", () => {
    expect(deliveryKind({ state: "pending", attempts: 0 })).toBe("queued");
  });

  it("is running for a delivery that is being tried", () => {
    expect(deliveryKind({ state: "pending", attempts: 2 })).toBe("running");
  });
});

describe("DeliveryState", () => {
  it.each([
    [aNotification({ state: "delivered", attempts: 1 }), "Delivered", "pill-ok"],
    [aNotification({ state: "failed", attempts: 5 }), "Failed", "pill-bad"],
    [aNotification({ state: "pending", attempts: 0 }), "Queued", "pill-neutral"],
    [aNotification({ state: "pending", attempts: 2 }), "Retrying", "pill-accent"],
  ])("names %o in words with its glyph", (notification, word, tone) => {
    render(<DeliveryState notification={notification} />);

    const label = screen.getByText(word);
    expect(label.closest(".pill")).toHaveClass(tone);
    expect(label.closest(".pill")?.querySelector("svg")).not.toBeNull();
  });
});
