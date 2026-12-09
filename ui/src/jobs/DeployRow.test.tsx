import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18next from "i18next";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { DeployOut } from "../api/jobs";
import { aDeploy, DEPLOY_VERSION } from "../test/jobs";
import { DeployRow } from "./DeployRow";

const when = (iso: string): string =>
  new Intl.DateTimeFormat(i18next.language, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );

/**
 * Renders one row in a table.
 *
 * @param deploy - The deploy.
 * @param current - Whether it is current.
 * @param onRollBack - The rollback's opener.
 * @returns The row.
 */
function renderRow(
  deploy: DeployOut,
  current = false,
  onRollBack: (() => void) | null = null,
): HTMLElement {
  render(
    <MemoryRouter>
      <table>
        <tbody>
          <DeployRow deploy={deploy} current={current} onRollBack={onRollBack} />
        </tbody>
      </table>
    </MemoryRouter>,
  );
  return screen.getByRole("row");
}

describe("DeployRow", () => {
  it("shows status, kind, short commit, repository, who and when", () => {
    const deploy = aDeploy();
    const row = renderRow(deploy);

    expect(within(row).getByText("Succeeded")).toBeInTheDocument();
    expect(row).toHaveTextContent("Deploy");
    expect(within(row).getByText("4f9d2a7").closest("code")).toHaveClass("jobs-commit");
    expect(row).toHaveTextContent("analytics");
    expect(row).toHaveTextContent("ana.nowak");
    expect(within(row).getByText(when(deploy.created_at))).toHaveAttribute(
      "dateTime",
      deploy.created_at,
    );
    expect(row).not.toHaveTextContent("current");
  });

  it("shows a status and a kind it does not know by their code", () => {
    const row = renderRow(aDeploy({ status: "verifying" as never, kind: "canary" as never }));

    expect(row.querySelector(".status-glyph-other")).not.toBeNull();
    expect(row).toHaveTextContent("verifying");
    expect(row).toHaveTextContent("canary");
    expect(row).not.toHaveTextContent("jobs.deploys");
  });

  it("writes each kind in words, and a ref or no commit before one is known", () => {
    const dryRun = renderRow(aDeploy({ kind: "dry_run", resolved_sha: null, status: "running" }));
    expect(dryRun).toHaveTextContent("Dry run");
    expect(dryRun).toHaveTextContent("main");
    dryRun.remove();

    const rollback = renderRow(
      aDeploy({ kind: "rollback", status: "queued", resolved_sha: null, requested_ref: null }),
    );
    expect(rollback).toHaveTextContent("Rollback");
    expect(rollback).toHaveTextContent("not known yet");
    expect(rollback.querySelector("code")).toBeNull();
  });

  it("writes the commit's subject after its ID, and the ID alone for a deploy without one", () => {
    const row = renderRow(aDeploy({ commit_subject: "Review 4-6: four jobs" }), true);
    expect(row).toHaveTextContent("4f9d2a7 · Review 4-6: four jobs › · current");
    expect(within(row).getByText("Review 4-6: four jobs")).toHaveClass("truncate");
    row.remove();

    const marked = renderRow(aDeploy({ commit_subject: "Fix\u202Egnp.exe" }));
    expect(marked).toHaveTextContent("4f9d2a7 · Fix");
    expect(marked).toHaveTextContent("U+202E");
    marked.remove();

    expect(renderRow(aDeploy({ project_version_id: null }))).toHaveTextContent(/4f9d2a7analytics/u);
  });

  it("says current in words on the current version", () => {
    expect(renderRow(aDeploy(), true)).toHaveTextContent("4f9d2a7 › · current");
  });

  it("opens the version a deploy made from its commit", () => {
    const row = renderRow(aDeploy({ commit_subject: "Review 4-6: four jobs" }));

    const link = within(row).getByRole("link", { name: "4f9d2a7 · Review 4-6: four jobs" });
    expect(link).toHaveAttribute("href", `/jobs/prod/versions/${DEPLOY_VERSION}`);
    expect(link).toHaveClass("jobs-version-link");
    expect(within(link).getByText("4f9d2a7").closest("code")).toHaveClass("jobs-commit");
    expect(within(link).getByText("Review 4-6: four jobs")).toHaveClass("truncate");
    // The quiet mark is for the eye; the link's name is the commit and its subject.
    expect(within(link).getByText("›")).toHaveAttribute("aria-hidden", "true");
    expect(within(row).getAllByRole("link")).toHaveLength(1);
  });

  it("keeps a deploy that made no version as text", () => {
    for (const deploy of [
      aDeploy({ status: "failed", project_version_id: null, commit_subject: "Add stores" }),
      aDeploy({ kind: "dry_run", project_version_id: null }),
    ]) {
      const row = renderRow(deploy);
      expect(within(row).queryByRole("link")).toBeNull();
      expect(row).not.toHaveTextContent("›");
      expect(within(row).getByText("4f9d2a7").closest("code")).toHaveClass("jobs-commit");
      row.remove();
    }
  });

  it("says an account since deleted for a submitter that is gone", () => {
    expect(renderRow(aDeploy({ submitted_by: null }))).toHaveTextContent(
      "an account since deleted",
    );
  });

  it("shows the first line of a failed deploys message with hidden characters marked", () => {
    const failed = renderRow(
      aDeploy({
        status: "failed",
        error_message:
          "lakana.yaml: job daily‮_sales has no select\nTraceback (most recent call last)",
      }),
    );
    expect(within(failed).getByText("Failed")).toBeInTheDocument();
    expect(failed).toHaveTextContent("lakana.yaml: job dailyU+202E_sales has no select");
    expect(failed).not.toHaveTextContent("Traceback");
    failed.remove();

    // A failure without a message still says why the cell is there.
    for (const message of [null, "\n"]) {
      const silent = renderRow(aDeploy({ status: "failed", error_message: message }));
      expect(silent).toHaveTextContent("The deploy failed without saying why.");
      silent.remove();
    }
  });

  it("has no row link and no button where nothing is offered", () => {
    const row = renderRow(aDeploy({ project_version_id: null }));

    expect(within(row).queryByRole("link")).toBeNull();
    expect(row).not.toHaveTextContent("›");
    expect(within(row).queryByRole("button")).toBeNull();
    expect(row.querySelector("a.row-name")).toBeNull();
  });

  it("names a deploy whose commit is not known by its repository alone", () => {
    const row = renderRow(aDeploy({ resolved_sha: null, requested_ref: null }), false, vi.fn());

    expect(within(row).getByRole("button")).toHaveAccessibleName(
      "Roll back to this… (analytics at )",
    );
  });

  it("offers Roll back to this… named by the repository and the commit", async () => {
    const onRollBack = vi.fn();
    const row = renderRow(aDeploy(), false, onRollBack);

    const button = within(row).getByRole("button", {
      name: "Roll back to this… (analytics at 4f9d2a7)",
    });
    expect(button).toHaveTextContent(/^Roll back to this…/u);
    await userEvent.click(button);
    expect(onRollBack).toHaveBeenCalledTimes(1);
  });

  it("offers Undeploy… named by the repository and the environment", async () => {
    const onUndeploy = vi.fn();
    render(
      <MemoryRouter>
        <table>
          <tbody>
            <DeployRow deploy={aDeploy()} current onRollBack={null} onUndeploy={onUndeploy} />
          </tbody>
        </table>
      </MemoryRouter>,
    );

    const button = screen.getByRole("button", { name: "Undeploy… (analytics from prod)" });
    expect(button).toHaveTextContent(/^Undeploy…/u);
    await userEvent.click(button);
    expect(onUndeploy).toHaveBeenCalledTimes(1);
  });

  it("holds Undeploy… while something else runs, pointing at the note that says what", async () => {
    const onUndeploy = vi.fn();
    render(
      <MemoryRouter>
        <p id="note">Rolling back analytics in prod to 4f9d2a7…</p>
        <table>
          <tbody>
            <DeployRow
              deploy={aDeploy()}
              current
              onRollBack={null}
              onUndeploy={onUndeploy}
              heldBy="note"
            />
          </tbody>
        </table>
      </MemoryRouter>,
    );

    const button = screen.getByRole("button", { name: "Undeploy… (analytics from prod)" });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription("Rolling back analytics in prod to 4f9d2a7…");
    await userEvent.click(button);
    expect(onUndeploy).not.toHaveBeenCalled();
    expect(button).toHaveFocus();
  });
});
