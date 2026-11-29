import { describe, expect, it, vi } from "vitest";

import { ApiError, CSRF_STORAGE_KEY, onSessionEnd, send, setCsrfToken } from "./client";
import {
  dismissNotice,
  getSession,
  listNotices,
  myAccess,
  signOut,
  signOutEverywhere,
} from "./session";

import { ADMIN_SESSION, fakeServer, whoami } from "../test/server";

describe("session", () => {
  it("reads the session without receiving or changing the CSRF token", async () => {
    const server = fakeServer({
      "GET /api/v1/sign-in/session": { status: 200, body: ADMIN_SESSION },
    });
    setCsrfToken("csrf-1");

    const session = await getSession();

    expect(session).not.toHaveProperty("csrf_token");
    expect(server.sent[0]?.headers["x-lakana-csrf"]).toBe("csrf-1");
    expect(localStorage.getItem(CSRF_STORAGE_KEY)).toBe("csrf-1");
  });

  it("forgets the CSRF token after signing out", async () => {
    const server = fakeServer({
      "DELETE /api/v1/sign-in/session": { status: 204 },
      "POST /api/v1/things": { status: 200, body: {} },
    });
    setCsrfToken("csrf-1");

    await signOut();
    await send("POST", "/api/v1/things", {});

    expect(server.sent[0]?.headers["x-lakana-csrf"]).toBe("csrf-1");
    expect(server.sent[1]?.headers).not.toHaveProperty("x-lakana-csrf");
    expect(localStorage.getItem(CSRF_STORAGE_KEY)).toBeNull();
  });

  it("forgets the CSRF token even when signing out fails", async () => {
    const server = fakeServer({
      "DELETE /api/v1/sign-in/session": { status: 500, body: { detail: "x" } },
      "POST /api/v1/things": { status: 200, body: {} },
    });
    setCsrfToken("csrf-1");

    await expect(signOut()).rejects.toBeInstanceOf(ApiError);
    await send("POST", "/api/v1/things", {});

    expect(localStorage.getItem(CSRF_STORAGE_KEY)).toBeNull();
    expect(server.sent[1]?.headers).not.toHaveProperty("x-lakana-csrf");
  });

  it.each([
    ["signing out", 204, (): Promise<void> => signOut()],
    ["signing out fails", 500, (): Promise<void> => signOut().catch(() => undefined)],
    ["signing out everywhere", 204, (): Promise<void> => signOutEverywhere("kim")],
  ])("ends the session for its listeners after %s", async (_, status, end) => {
    fakeServer({
      "DELETE /api/v1/sign-in/session": { status, body: { detail: "x" } },
      "DELETE /api/v1/principals/kim/sessions": { status: 204 },
    });
    const listener = vi.fn();
    const stop = onSessionEnd(listener);

    await end();
    stop();

    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("signs out everywhere through the person's sessions", async () => {
    const server = fakeServer({
      "DELETE /api/v1/principals/a b/sessions": { status: 204 },
    });
    setCsrfToken("csrf-1");

    await signOutEverywhere("a b");

    expect(localStorage.getItem(CSRF_STORAGE_KEY)).toBeNull();
    expect(server.sent[0]).toMatchObject({
      method: "DELETE",
      path: "/api/v1/principals/a%20b/sessions",
      headers: { "x-lakana-csrf": "csrf-1" },
    });
  });

  it.each([
    [
      true,
      true,
      true,
      {
        name: "kim",
        admin: true,
        noAccessYet: false,
        mayDeploy: true,
        picture: null,
        expiringTokens: [],
      },
    ],
    [
      false,
      true,
      true,
      {
        name: "kim",
        admin: false,
        noAccessYet: false,
        mayDeploy: true,
        picture: null,
        expiringTokens: [],
      },
    ],
    [
      false,
      true,
      false,
      {
        name: "kim",
        admin: false,
        noAccessYet: false,
        mayDeploy: false,
        picture: null,
        expiringTokens: [],
      },
    ],
    [
      false,
      false,
      false,
      {
        name: "kim",
        admin: false,
        noAccessYet: true,
        mayDeploy: false,
        picture: null,
        expiringTokens: [],
      },
    ],
  ])(
    "reads admin %s, access %s and deploy %s from whoami",
    async (admin, has, deploy, expected) => {
      const server = fakeServer({
        "GET /api/v1/whoami": { status: 200, body: whoami("kim", admin, has, deploy) },
      });

      await expect(myAccess()).resolves.toEqual(expected);
      expect(server.sent.map((request) => request.path)).toEqual(["/api/v1/whoami"]);
    },
  );

  it("reads the etag of the person's picture from whoami", async () => {
    fakeServer({
      "GET /api/v1/whoami": {
        status: 200,
        body: { ...(whoami("kim", false, true) as object), picture: "e1" },
      },
    });

    await expect(myAccess()).resolves.toMatchObject({ picture: "e1" });
  });

  it("reads one's tokens that end within seven days from whoami", async () => {
    const soon = { key_id: "k7", name: "laptop", expires_at: "2026-12-03T09:00:00Z" };
    fakeServer({
      "GET /api/v1/whoami": {
        status: 200,
        body: { ...(whoami("kim", false, true) as object), expiring_tokens: [soon] },
      },
    });

    await expect(myAccess()).resolves.toMatchObject({ expiringTokens: [soon] });
  });

  it("lists notices in the background and dismisses one", async () => {
    const notice = {
      id: "n-1",
      kind: "recovery_used",
      subject: "kim",
      created_at: "2026-11-08T10:00:00Z",
    };
    const server = fakeServer({
      "GET /api/v1/sign-in/notices": { status: 200, body: [notice] },
      "DELETE /api/v1/sign-in/notices/n-1": { status: 204 },
    });

    await expect(listNotices()).resolves.toEqual([notice]);
    await dismissNotice("n-1");

    expect(server.sent[0]?.headers["x-lakana-background"]).toBe("1");
    expect(server.sent[1]).toMatchObject({ method: "DELETE", path: "/api/v1/sign-in/notices/n-1" });
  });
});
