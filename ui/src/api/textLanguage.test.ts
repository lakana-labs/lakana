import { describe, expect, it } from "vitest";

import { getCatalogLanguages, getTextLanguage, setTextLanguage } from "./textLanguage";

import { fakeServer, whoami, withoutSessionReads } from "../test/server";

describe("text language api", () => {
  it("reads the languages", async () => {
    const server = fakeServer({
      "GET /api/v1/tables/languages": {
        status: 200,
        body: { main_language: "en", items: ["de", "en", "fr"] },
      },
    });

    expect(await getCatalogLanguages()).toEqual({
      main_language: "en",
      items: ["de", "en", "fr"],
    });

    const [request] = withoutSessionReads(server);
    expect(request?.method).toBe("GET");
    expect(request?.path).toBe("/api/v1/tables/languages?limit=1000");
  });

  it("reads the stored language from whoami", async () => {
    const server = fakeServer({
      "GET /api/v1/whoami": {
        status: 200,
        body: { ...(whoami("kim", false) as object), language: "de" },
      },
    });

    expect(await getTextLanguage()).toBe("de");

    expect(withoutSessionReads(server)[0]?.path).toBe("/api/v1/whoami");
  });

  it("reads no stored language as null", async () => {
    fakeServer({ "GET /api/v1/whoami": { status: 200, body: whoami("kim", false) } });

    expect(await getTextLanguage()).toBeNull();
  });

  it("saves a language and Automatic as null, without a passkey touch", async () => {
    const server = fakeServer({
      "PATCH /api/v1/whoami": (request) => ({
        status: 200,
        body: {
          ...(whoami("kim", false) as object),
          language: (request.body as { language: string | null }).language,
        },
      }),
    });

    expect(await setTextLanguage("fr")).toBe("fr");
    expect(await setTextLanguage(null)).toBeNull();

    const sent = withoutSessionReads(server);
    expect(sent.map((request) => [request.method, request.path, request.body])).toEqual([
      ["PATCH", "/api/v1/whoami", { language: "fr" }],
      ["PATCH", "/api/v1/whoami", { language: null }],
    ]);
    // `guarded` would have read the session first; nothing but the two writes was sent.
    expect(server.sent).toHaveLength(2);
  });
});
