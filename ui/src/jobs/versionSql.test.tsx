import { describe, expect, it } from "vitest";

import { aVersionAsset, aVersionCheck } from "../test/jobs";
import { ownWords, sqlShown } from "./versionSql";

describe("a version entry's SQL", () => {
  it("is shown without a reason and without tables the reader may not read", () => {
    expect(sqlShown(aVersionAsset())).toBe(true);
    expect(sqlShown(aVersionAsset({ hidden_credentials: 2 }))).toBe(true);
    expect(sqlShown(aVersionAsset({ content_reason: "not_scanned" }))).toBe(false);
    expect(sqlShown(aVersionCheck({ hidden_references: 1, content_reason: "restricted" }))).toBe(
      false,
    );
  });

  it("is said in this interface's words for every reason it knows, and not for a newer one", () => {
    expect(ownWords(aVersionAsset({ content_reason: "scan_incomplete" }))).toBe(true);
    expect(ownWords(aVersionCheck({ hidden_references: 2, content_reason: "too_large" }))).toBe(
      true,
    );
    expect(ownWords(aVersionAsset({ content_reason: "too_large" }))).toBe(false);
    // A shown entry has no reason: the server's sentence is null too.
    expect(ownWords(aVersionAsset())).toBe(false);
  });
});
