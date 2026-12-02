"""The whoami resource of the platform API.

Describes the authenticated caller back to itself. It needs authentication
but performs no authorization check: it reveals nothing a 200-versus-401
probe of any other route doesn't already, and `lakana login` uses it to
confirm a credential before saving it. `PATCH` sets the caller's own
preferred language, a self-service display preference.
"""

from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, Depends

from lakana_core.auth import PrincipalRef
from lakana_core.grants.service import GrantService
from lakana_core.identity.pats import PatService
from lakana_core.identity.pictures import PictureService
from lakana_core.identity.principals import PrincipalService
from lakana_server.api.platform.schemas import (
    CiTokenScopeOut,
    ExpiringTokenOut,
    ProfileIn,
    TaskTokenScopeOut,
    WhoamiOut,
)
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import (
    get_grant_service,
    get_pat_service,
    get_picture_service,
    get_principal,
    get_principal_service,
)

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/whoami",
    tags=["whoami"],
    responses=errors(401),
)


@router.get("", response_model=WhoamiOut)
def whoami(
    principal: PrincipalRef = Depends(get_principal),
    grants: GrantService = Depends(get_grant_service),
    pictures: PictureService = Depends(get_picture_service),
    principals: PrincipalService = Depends(get_principal_service),
    pats: PatService = Depends(get_pat_service),
) -> WhoamiOut:
    """Show who is calling.

    Answers with the name and type of the principal the credential signs in as and, for a
    task or CI token, the scope of that token. Any valid credential may ask. `admin` says
    whether the caller holds the `ADMIN` role on the instance and may use the administrator
    routes with this credential (never with a task or CI token), `has_access` whether it has
    any grant at all (any scope, directly or through a group), `may_deploy` whether it may
    deploy in at least one environment with this credential, `secret_environments` the
    environments where it may manage secrets with it, `manage_policy` whether it may manage
    row filters and column masks with it, `reads_environments` whether it may read environments
    with it, on the instance or in at least one (and so the repositories), `instance_actions`
    the actions it may take on the instance with it, and `managed_environments` the
    environments it may manage with it (deleted ones too, until their files are deleted): the
    web interface shows the administration areas, tells a new person to ask for access, shows
    the deploy steps of Home and offers its Secrets, Row filters & masks and Repositories pages,
    the instance-wide actions of Settings and each environment's own, from these eight.
    `picture` is the etag of your profile picture, or `null` without one.
    `token_window_ends_at` is, for a person linked to the identity provider, until when their
    personal tokens work without another sign-in there. `expiring_tokens` lists your own personal
    tokens that stop working within seven days, for the notice the web interface and `lakana
    whoami` show.

    Parameters
    ----------
    principal
        The authenticated caller.
    grants
        The grant service for this request, asked about the caller only.
    pictures
        The picture service, for the caller's picture etag.
    principals
        The principal service, for the caller's token window.
    pats
        The token service, for the caller's tokens that end soon.

    Returns
    -------
    WhoamiOut
        The caller's name, type, preferred language and access, plus its task-token scope or
        its CI token's scope if it authenticated with one of those.
    """
    return _describe(principal, grants, pictures, principals, pats)


def _describe(
    principal: PrincipalRef,
    grants: GrantService,
    pictures: PictureService,
    principals: PrincipalService,
    pats: PatService,
) -> WhoamiOut:
    """Describe the caller.

    Parameters
    ----------
    principal
        The authenticated caller.
    grants
        The grant service, asked about the caller only.
    pictures
        The picture service, asked for the caller's picture etag only.
    principals
        The principal service, for the caller's token window.
    pats
        The token service, for the caller's tokens that end soon.

    Returns
    -------
    WhoamiOut
        The answer of `GET /api/v1/whoami`.
    """
    scope = principal.task_scope
    ci = principal.ci_scope
    return WhoamiOut(
        name=principal.name,
        type=principal.type.value,
        task_token=None
        if scope is None
        else TaskTokenScopeOut(environment=scope.environment, asset_scope=list(scope.asset_scope)),
        ci_token=None
        if ci is None
        else CiTokenScopeOut(
            rule_id=ci.rule_id,
            environment=ci.environment,
            repository=ci.repository,
            kinds=sorted(ci.kinds),
            sha=ci.sha,
            expires_at=ci.expires_at,
            used=ci.used,
        ),
        language=principal.language,
        admin=grants.is_admin(principal),
        has_access=grants.has_any_grant(principal),
        may_deploy=grants.may_deploy_somewhere(principal),
        secret_environments=grants.secret_environments(principal),
        manage_policy=grants.may_manage_policies(principal),
        reads_environments=grants.reads_some_environment(principal),
        instance_actions=grants.instance_actions(principal),
        managed_environments=grants.managed_environments(principal),
        picture=pictures.etag_of(principal.id),
        token_window_ends_at=principals.own_token_window_ends_at(principal),
        expiring_tokens=[
            ExpiringTokenOut(key_id=row.key_id, name=row.name, expires_at=row.expires_at)
            for row in pats.expiring(principal)
            if row.expires_at is not None
        ],
    )


@router.patch("", response_model=WhoamiOut, responses=errors(403))
def set_profile(
    body: ProfileIn,
    principal: PrincipalRef = Depends(get_principal),
    principals: PrincipalService = Depends(get_principal_service),
    grants: GrantService = Depends(get_grant_service),
    pictures: PictureService = Depends(get_picture_service),
    pats: PatService = Depends(get_pat_service),
) -> WhoamiOut:
    """Set your preferred language.

    Catalog texts are then shown in it unless a request asks for another (`lang`). Any person may
    set their own; a task or CI token may not (403). Answers 422 for a value that is not a
    language tag.

    Parameters
    ----------
    body
        The new `language`, or `null`.
    principal
        The authenticated caller.
    principals
        The principal service for this request.
    grants
        The grant service for this request, asked about the caller only.
    pictures
        The picture service, for the caller's picture etag.
    pats
        The token service, for the caller's tokens that end soon.

    Returns
    -------
    WhoamiOut
        Who you are, with the language now stored.
    """
    stored = principals.set_own_language(principal, body.language)
    return _describe(replace(principal, language=stored), grants, pictures, principals, pats)
