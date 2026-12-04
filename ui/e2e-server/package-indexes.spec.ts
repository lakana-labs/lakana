import { expect, test } from "@playwright/test";

import {
  ageThePasskeyTouch,
  createEnvironment,
  createPackageIndex,
  createSecret,
  deletePackageIndex,
  grantOn,
  invitedPerson,
  makeAdministrator,
  skipTheWelcome,
  uniqueName,
  violations,
} from "./helpers";

/** The index the administrator adds, and its credential secret's name. */
const CORP = "corp";
const CORP_SECRET = "corp-pypi";

test("an administrator adds an index and sees where its secret is set", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "signs in with a virtual authenticator");
  const dev = uniqueName("dev");
  await createEnvironment(request, dev);
  const admin = await invitedPerson(browser, request, (name) => makeAdministrator(request, name));
  const { page } = admin;
  await skipTheWelcome(page);
  const writes: string[] = [];
  page.on("request", (sent) => {
    const path = new URL(sent.url()).pathname;
    if (sent.method() !== "GET" && path.startsWith("/api/v1/")) {
      writes.push(`${sent.method()} ${path}`);
    }
  });

  await page.goto("/settings/package-indexes");
  await expect(page.getByText("No package index is registered yet.")).toBeVisible();
  // The touch is old, so Add index asks for the passkey before it sends anything.
  ageThePasskeyTouch(admin.name);
  await page.getByRole("button", { name: "Add index" }).click();
  const add = page.getByRole("dialog", { name: "Add a package index" });
  await add.getByRole("textbox", { name: "Name" }).fill(CORP);
  await add.getByRole("textbox", { name: "URL" }).fill("https://pypi.corp.example/simple");
  await add.getByRole("textbox", { name: "Credential secret (optional)" }).fill(CORP_SECRET);
  await add.getByRole("button", { name: "Add index" }).click();
  await expect(page).toHaveURL(new RegExp(`/settings/package-indexes/${CORP}$`));
  await expect(page.getByRole("heading", { level: 1, name: CORP })).toBeVisible();
  expect(writes).toEqual([
    "POST /api/v1/sign-in/step-up/options",
    "POST /api/v1/sign-in/step-up",
    "POST /api/v1/package-indexes",
  ]);

  // An administrator reads every environment: the secret is set in none of them yet.
  const where = page.getByRole("region", { name: "Where the secret is set" });
  const rows = where.getByRole("row");
  await expect(rows.filter({ hasText: dev })).toContainText("Not set");
  const states = (await rows.allTextContents()).slice(1);
  expect(states.length).toBeGreaterThan(0);
  expect(states.filter((row) => !row.endsWith("Not set"))).toEqual([]);
  expect(await violations(page), "an index's page").toEqual([]);

  await createSecret(request, dev, CORP_SECRET, { kind: "package_index", target: CORP });
  await page.reload();
  await expect(rows.filter({ hasText: dev })).toContainText(/Set$/);
  await expect(rows.filter({ hasText: dev })).not.toContainText("Not set");

  await page.getByRole("button", { name: `Edit package index ${CORP}` }).click();
  const edit = page.getByRole("dialog");
  await edit.getByRole("textbox", { name: "URL" }).fill("https://pypi.corp.example/simple/v2");
  await edit.getByRole("button", { name: "Save" }).click();
  await expect(edit).toBeHidden();
  await expect(page.getByText("https://pypi.corp.example/simple/v2")).toBeVisible();

  await page.getByRole("button", { name: `Remove package index ${CORP}` }).click();
  const remove = page.getByRole("dialog");
  await remove.getByRole("textbox", { name: `Type ${CORP} to remove it` }).fill(CORP);
  await remove.getByRole("button", { name: "Remove index" }).click();
  await expect(page).toHaveURL(/\/settings\/package-indexes$/);
  await expect(page.getByText("No package index is registered yet.")).toBeVisible();
  await page.context().close();
});

test("a reader of one environment sees the list and its state there, and no Add", async ({
  browser,
  browserName,
  request,
}) => {
  test.skip(browserName !== "chromium", "signs in with a virtual authenticator");
  const index = uniqueName("team");
  const secret = `${index}-pypi`;
  const read = uniqueName("read");
  const other = uniqueName("other");
  await createEnvironment(request, read);
  await createEnvironment(request, other);
  await createPackageIndex(request, {
    name: index,
    url: "https://pypi.team.example/simple",
    credential_secret: secret,
  });
  await createSecret(request, read, secret, { kind: "package_index", target: index });
  const { page } = await invitedPerson(browser, request, (name) =>
    grantOn(request, name, "READ_ENVIRONMENT", read),
  );
  await skipTheWelcome(page);

  await page.goto("/settings/package-indexes");
  const list = page.getByRole("region", { name: "Package indexes" });
  await expect(list.getByRole("link", { name: index })).toBeVisible();
  await expect(list.getByText(secret)).toBeVisible();
  await expect(page.getByRole("button", { name: "Add index" })).toHaveCount(0);
  expect(await violations(page), "the list, read-only").toEqual([]);

  await list.getByRole("link", { name: index }).click();
  await expect(page.getByRole("heading", { level: 1, name: index })).toBeVisible();
  // Only the environment the person reads, never a guess at the others.
  const rows = page.getByRole("region", { name: "Where the secret is set" }).getByRole("row");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(1)).toContainText(read);
  await expect(rows.nth(1)).toContainText(/Set$/);
  await expect(page.getByText(other)).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^(Edit|Remove) / })).toHaveCount(0);
  expect(await violations(page), "an index's page, read-only").toEqual([]);
  await page.context().close();
  await deletePackageIndex(request, index);
});
