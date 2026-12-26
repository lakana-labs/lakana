/**
 * Where each step of Get started goes, for Home's list and the tour's last step.
 *
 * @packageDocumentation
 */
import type { GetStartedStepId } from "../api";
import { DOCS_URL, TUTORIAL_URL } from "../shell/docs";

/** Where a step goes: a place in the interface, or a page of the documentation site. */
type Way = { readonly to: string } | { readonly href: string; readonly command?: string };

/** The way of each step. */
const STEP_WAYS: Record<GetStartedStepId, Way> = {
  connect_repository: { to: "/settings/repositories/new" },
  invite_team: { to: "/settings/sign-in/invites" },
  add_passkey: { to: "/account" },
  deploy_project: { href: TUTORIAL_URL, command: "lakana deploy --env dev" },
  deploy_project_local: {
    href: TUTORIAL_URL,
    command: 'lakana repo create analytics --kind local --url "$PWD"',
  },
  ci_deploy: { href: `${DOCS_URL}how-to/deploy-from-github-actions/` },
  open_table: { to: "/catalog" },
  run_query: { to: "/queries" },
};

/**
 * The way to do a step.
 *
 * @param id - The step, as the server names it.
 * @returns The way; null for a step a newer server adds, which has no link here.
 */
export function wayOf(id: string): Way | null {
  return Object.hasOwn(STEP_WAYS, id) ? STEP_WAYS[id as GetStartedStepId] : null;
}
