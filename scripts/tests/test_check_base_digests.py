"""Tests for the check that the shipped images' base digests have not gone stale (#516)."""

from __future__ import annotations

import email.message
import io
import json
import re
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from scripts import check_base_digests as check

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 30, 3, 0, tzinfo=UTC)

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
UV = "sha256:" + "c" * 64

INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def _amd64(digest: str) -> str:
    return "sha256:" + digest[-8:].rjust(64, "1")


def _config(digest: str) -> str:
    return "sha256:" + digest[-8:].rjust(64, "2")


class FakeRegistry:
    """A registry that wants a bearer token, answers tags and serves index, manifest and config.

    Parameters
    ----------
    tags
        ``(repository, tag)`` → the digest the tag points to today.
    built
        Image digest → when its amd64 image was built.
    """

    TOKEN = "token-1"

    def __init__(
        self, tags: dict[tuple[str, str], str], built: dict[str, datetime], *, host: str
    ) -> None:
        """Hold the registry's contents."""
        self.tags = tags
        self.built = built
        self.host = host
        self.requests: list[tuple[str, str]] = []
        """The token requests and the requests answered with the token: method and URL."""

    def __call__(self, url: str, headers: dict[str, str], method: str) -> check.Response:
        """Answer one request as a registry would.

        Parameters
        ----------
        url
            The URL asked for.
        headers
            The request headers.
        method
            ``GET`` or ``HEAD``.

        Returns
        -------
        check.Response
            The answer.
        """
        realm = f"https://{self.host}/token"
        if url.startswith(realm):
            self.requests.append((method, url))
            return check.Response(200, {}, json.dumps({"token": self.TOKEN}).encode())
        if headers.get("Authorization") != f"Bearer {self.TOKEN}":
            challenge = f'Bearer realm="{realm}",service="{self.host}"'
            return check.Response(401, {"www-authenticate": challenge}, b"")
        self.requests.append((method, url))
        prefix = f"https://{self.host}/v2/"
        repository, kind, reference = url.removeprefix(prefix).rsplit("/", 2)
        if kind == "manifests" and not reference.startswith("sha256:"):
            digest = self.tags.get((repository, reference))
            if digest is None:
                return check.Response(404, {}, b"")
            return check.Response(200, {"docker-content-digest": digest}, b"")
        if kind == "manifests" and reference in self.built:
            body = {
                "mediaType": INDEX,
                "manifests": [
                    {"digest": "sha256:" + "9" * 64, "platform": {"os": "unknown"}},
                    {
                        "digest": _amd64(reference),
                        "mediaType": MANIFEST,
                        "platform": {"architecture": "amd64", "os": "linux"},
                    },
                ],
            }
            return check.Response(200, {"content-type": INDEX}, json.dumps(body).encode())
        for digest, when in self.built.items():
            if kind == "manifests" and reference == _amd64(digest):
                body = {"mediaType": MANIFEST, "config": {"digest": _config(digest)}}
                return check.Response(200, {"content-type": MANIFEST}, json.dumps(body).encode())
            if kind == "blobs" and reference == _config(digest):
                body = {"created": when.isoformat().replace("+00:00", "Z"), "os": "linux"}
                return check.Response(200, {}, json.dumps(body).encode())
        return check.Response(404, {}, b"")


def _pin(image: str, tag: str, digest: str, dockerfile: str = "Dockerfile") -> check.Pin:
    return check.Pin(dockerfile=dockerfile, line=1, image=image, tag=tag, digest=digest)


def test_a_from_line_names_its_image_tag_and_digest() -> None:
    """A stage that names an earlier one, or an image without a digest, is no pin."""
    text = (
        "ARG PYTHON=3.14\n"
        f"FROM ghcr.io/astral-sh/uv:0.13.10@{UV} AS uv\n"
        f"FROM python:3.11-slim@{OLD} AS py3.11\n"
        "FROM py${PYTHON}\n"
        "FROM builder\n"
        f"FROM --platform=linux/amd64 alpine:3.24@{NEW}\n"
    )
    assert check.parse_pins(text, "Dockerfile.task") == [
        check.Pin("Dockerfile.task", 2, "ghcr.io/astral-sh/uv", "0.13.10", UV),
        check.Pin("Dockerfile.task", 3, "python", "3.11-slim", OLD),
        check.Pin("Dockerfile.task", 6, "alpine", "3.24", NEW),
    ]


def test_a_line_that_is_no_pin_is_read_in_linear_time() -> None:
    """Code scanning flagged a nested repetition in the pattern; a long odd line is no pin."""
    started = time.perf_counter()
    assert check.parse_pins("FROM " + "!/" * 50_000 + "\n", "Dockerfile") == []
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize(
    ("image", "where"),
    [
        ("python", ("registry-1.docker.io", "library/python")),
        ("someone/tool", ("registry-1.docker.io", "someone/tool")),
        ("docker.io/library/python", ("registry-1.docker.io", "library/python")),
        ("ghcr.io/astral-sh/uv", ("ghcr.io", "astral-sh/uv")),
        (
            "gcr.io/oss-fuzz-base/base-builder-python",
            ("gcr.io", "oss-fuzz-base/base-builder-python"),
        ),
    ],
)
def test_an_image_name_resolves_to_its_registry_and_repository(
    image: str, where: tuple[str, str]
) -> None:
    """A bare name is Docker Hub's official image, as `docker pull` reads it."""
    assert check.registry_and_repository(image) == where


def test_the_check_reads_every_base_image_of_the_shipped_images() -> None:
    """The server image and the task images: the python stages and the uv image of each."""
    pins = check.read_pins(ROOT)
    assert (
        {p.dockerfile for p in pins} == set(check.DOCKERFILES) == {"Dockerfile", "Dockerfile.task"}
    )
    for dockerfile in check.DOCKERFILES:
        images = {p.image for p in pins if p.dockerfile == dockerfile}
        assert images == {"python", "ghcr.io/astral-sh/uv"}, dockerfile
    task = {p.tag for p in pins if p.dockerfile == "Dockerfile.task" and p.image == "python"}
    assert task == {"3.11-slim", "3.12-slim", "3.13-slim", "3.14-slim"}


def test_the_checked_files_are_ones_dependabot_updates() -> None:
    """A stale digest here means Dependabot's docker update did not raise it."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    directories = {u["directory"] for u in config["updates"] if u["package-ecosystem"] == "docker"}
    assert "/" in directories
    assert all("/" not in name for name in check.DOCKERFILES)


def _registry(tags: dict[tuple[str, str], str], built: dict[str, datetime]) -> FakeRegistry:
    return FakeRegistry(tags, built, host="registry-1.docker.io")


def test_a_pin_on_the_tag_s_current_digest_passes_however_old() -> None:
    """An image nobody has rebuilt is not stale: there is nothing newer to move to."""
    registry = _registry({("library/python", "3.14-slim"): OLD}, {OLD: NOW - timedelta(days=90)})
    pins = [_pin("python", "3.14-slim", OLD)]
    assert check.find_stale(pins, check.Registry(registry), NOW) == []


def test_a_pin_behind_its_tag_passes_while_its_image_is_young() -> None:
    """Docker Hub re-pushes the slim tags every few days; a week behind is Dependabot's rhythm."""
    registry = _registry(
        {("library/python", "3.14-slim"): NEW},
        {OLD: NOW - check.MAX_AGE + timedelta(hours=1), NEW: NOW - timedelta(days=1)},
    )
    pins = [_pin("python", "3.14-slim", OLD)]
    assert check.find_stale(pins, check.Registry(registry), NOW) == []


def test_a_pin_behind_its_tag_fails_once_its_image_is_older_than_the_limit() -> None:
    """The weeks-old digest of #516: the tag moved on and Dependabot opened no pull request."""
    registry = _registry(
        {("library/python", "3.14-slim"): NEW},
        {OLD: NOW - timedelta(days=40), NEW: NOW - timedelta(days=1)},
    )
    pins = [check.Pin("Dockerfile.task", 19, "python", "3.14-slim", OLD)]
    (problem,) = check.find_stale(pins, check.Registry(registry), NOW)
    assert problem == (
        f"Dockerfile.task:19: python:3.14-slim is pinned to {OLD}, built 2026-10-21 (40 days ago); "
        f"the tag now points to {NEW}. Dependabot's docker update should have raised it: see "
        'docs/agent/security.md, "Image scan".'
    )


def test_one_digest_pinned_in_two_files_is_looked_up_once() -> None:
    """Both images pin the same 3.14 digest; the registry's rate limit counts every manifest."""
    registry = _registry(
        {("library/python", "3.14-slim"): NEW},
        {OLD: NOW - timedelta(days=40), NEW: NOW - timedelta(days=1)},
    )
    pins = [_pin("python", "3.14-slim", OLD, f) for f in ("Dockerfile", "Dockerfile.task")]
    problems = check.find_stale(pins, check.Registry(registry), NOW)
    assert [p.split(":")[0] for p in problems] == ["Dockerfile", "Dockerfile.task"]
    tag_lookups = [r for r in registry.requests if r[0] == "HEAD"]
    assert len(tag_lookups) == 1
    index = f"https://registry-1.docker.io/v2/library/python/manifests/{OLD}"
    assert registry.requests.count(("GET", index)) == 1


def test_the_registry_s_token_is_fetched_for_the_repository_and_reused() -> None:
    """Docker Hub and ghcr.io answer 401 with a challenge; the token comes from its realm."""
    registry = FakeRegistry(
        {("astral-sh/uv", "0.13.10"): UV}, {UV: NOW - timedelta(days=5)}, host="ghcr.io"
    )
    client = check.Registry(registry)
    assert client.current_digest("ghcr.io", "astral-sh/uv", "0.13.10") == UV
    assert client.built("ghcr.io", "astral-sh/uv", UV) == NOW - timedelta(days=5)
    tokens = [url for _, url in registry.requests if url.startswith("https://ghcr.io/token")]
    assert tokens == [
        "https://ghcr.io/token?service=ghcr.io&scope=repository%3Aastral-sh%2Fuv%3Apull"
    ]


def test_a_tag_the_registry_does_not_know_is_an_error_not_a_pass() -> None:
    """A check that passes when it cannot look is no check."""
    registry = _registry({}, {})
    with pytest.raises(check.RegistryError, match=r"python:3\.14-slim.*404"):
        check.find_stale([_pin("python", "3.14-slim", OLD)], check.Registry(registry), NOW)


def test_main_reports_the_stale_pins_and_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 1 with one line per stale pin; exit 0 and a summary when none is."""
    stale = _registry(
        {("library/python", "3.14-slim"): NEW},
        {OLD: NOW - timedelta(days=40), NEW: NOW - timedelta(days=1)},
    )
    monkeypatch.setattr(check, "read_pins", lambda root: [_pin("python", "3.14-slim", OLD)])
    assert check.main([], transport=stale, now=NOW) == 1
    assert "python:3.14-slim is pinned to" in capsys.readouterr().err

    fresh = _registry({("library/python", "3.14-slim"): OLD}, {OLD: NOW - timedelta(days=2)})
    assert check.main([], transport=fresh, now=NOW) == 0
    assert "1 base image digest" in capsys.readouterr().out


def test_main_fails_when_the_registry_cannot_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A registry error fails the run with its reason, as a stale pin does."""
    monkeypatch.setattr(check, "read_pins", lambda root: [_pin("python", "3.14-slim", OLD)])
    assert check.main([], transport=_registry({}, {}), now=NOW) == 1
    assert "404" in capsys.readouterr().err


def test_main_takes_no_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    """A wrong call is exit 2."""
    assert check.main(["--days", "3"]) == 2
    assert "usage" in capsys.readouterr().err


class Scripted:
    """A transport that answers each URL from a table, and 404 for any other.

    Parameters
    ----------
    answers
        URL → the answer.
    """

    def __init__(self, answers: dict[str, check.Response]) -> None:
        """Hold the table."""
        self.answers = answers
        self.headers: list[dict[str, str]] = []
        """The headers of each request, in order."""

    def __call__(self, url: str, headers: dict[str, str], method: str) -> check.Response:
        """Answer from the table.

        Parameters
        ----------
        url
            The URL asked for.
        headers
            The request headers.
        method
            ``GET`` or ``HEAD``.

        Returns
        -------
        check.Response
            The answer.
        """
        self.headers.append(headers)
        return self.answers.get(url, check.Response(404, {}, b""))


HOST = "registry.example"
V2 = f"https://{HOST}/v2/team/tool"


def _doc(body: dict) -> check.Response:
    return check.Response(200, {}, json.dumps(body).encode())


def test_a_registry_that_challenges_with_another_scheme_is_an_error() -> None:
    """Only the anonymous bearer flow is read; a password prompt is no answer."""
    transport = Scripted(
        {f"{V2}/manifests/1.0": check.Response(401, {"www-authenticate": 'Basic realm="x"'}, b"")}
    )
    with pytest.raises(check.RegistryError, match="without a bearer challenge"):
        check.Registry(transport).current_digest(HOST, "team/tool", "1.0")


def test_a_challenge_without_a_service_still_gets_an_access_token() -> None:
    """A token endpoint may answer `access_token` (the OAuth name) instead of `token`."""
    realm = f"https://{HOST}/auth"
    transport = Scripted(
        {
            f"{realm}?scope=repository%3Ateam%2Ftool%3Apull": _doc({"access_token": "t"}),
            f"{V2}/manifests/1.0": check.Response(
                401, {"www-authenticate": f'Bearer realm="{realm}"'}, b""
            ),
        }
    )

    def answer(url: str, headers: dict[str, str], method: str) -> check.Response:
        if url.endswith("/manifests/1.0") and headers.get("Authorization") == "Bearer t":
            return check.Response(200, {"docker-content-digest": NEW}, b"")
        return transport(url, headers, method)

    assert check.Registry(answer).current_digest(HOST, "team/tool", "1.0") == NEW


def test_a_refused_token_is_an_error() -> None:
    """The realm's own refusal is named with its status."""
    realm = f"https://{HOST}/auth"
    challenge = f'Bearer realm="{realm}",service="{HOST}"'
    transport = Scripted(
        {f"{V2}/manifests/1.0": check.Response(401, {"www-authenticate": challenge}, b"")}
    )
    with pytest.raises(check.RegistryError, match="gave no pull token for team/tool: 404"):
        check.Registry(transport).current_digest(HOST, "team/tool", "1.0")


def test_a_single_platform_image_is_read_without_an_index() -> None:
    """An image pushed for one platform has a manifest, not an index; its config names the time."""
    config = "sha256:" + "d" * 64
    transport = Scripted(
        {
            f"{V2}/manifests/{OLD}": _doc({"mediaType": MANIFEST, "config": {"digest": config}}),
            f"{V2}/blobs/{config}": _doc({"created": "2026-11-01T12:00:00"}),
        }
    )
    built = check.Registry(transport).built(HOST, "team/tool", OLD)
    assert built == datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ({}, f"{HOST}/team/tool/manifests/{OLD}: 404"),
        (
            {f"{V2}/manifests/{OLD}": _doc({"manifests": [{"platform": {"os": "windows"}}]})},
            "has no linux/amd64 image",
        ),
        (
            {
                f"{V2}/manifests/{OLD}": _doc({"config": {"digest": UV}}),
                f"{V2}/blobs/{UV}": _doc({"os": "linux"}),
            },
            "its config names no build time",
        ),
    ],
    ids=["unknown digest", "no amd64 image", "no build time"],
)
def test_an_image_whose_age_cannot_be_read_is_an_error(
    answers: dict[str, check.Response], message: str
) -> None:
    """Each gap is named, so the failed run says what to look at."""
    with pytest.raises(check.RegistryError, match=re.escape(message)):
        check.Registry(Scripted(answers)).built(HOST, "team/tool", OLD)


class FakeAnswer:
    """What `urllib.request.urlopen` returns, as far as `send` reads it."""

    status = 200

    def __init__(self, digest: str) -> None:
        """Answer with a digest header."""
        self.headers = email.message.Message()
        self.headers["Docker-Content-Digest"] = digest

    def __enter__(self) -> FakeAnswer:
        """Open.

        Returns
        -------
        FakeAnswer
            Itself.
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """Close."""

    def read(self) -> bytes:
        """Read the body.

        Returns
        -------
        bytes
            The body.
        """
        return b"{}"


def test_send_keeps_the_token_from_a_redirect_and_returns_any_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A blob redirects to storage that must not see the registry's token; 401 is an answer."""
    sent: list[urllib.request.Request] = []
    answers: list[object] = [FakeAnswer(NEW)]

    def urlopen(request: urllib.request.Request, timeout: float) -> object:
        sent.append(request)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(check.urllib.request, "urlopen", urlopen)
    response = check.send(f"{V2}/manifests/1.0", {"Authorization": "Bearer t"}, "HEAD")
    assert response == check.Response(200, {"docker-content-digest": NEW}, b"{}")
    assert sent[0].get_method() == "HEAD"
    assert sent[0].unredirected_hdrs == {"Authorization": "Bearer t"}
    assert sent[0].headers == {}

    challenge = email.message.Message()
    challenge["WWW-Authenticate"] = "Bearer x"
    answers.append(urllib.error.HTTPError(V2, 401, "Unauthorized", challenge, io.BytesIO(b"no")))
    assert check.send(V2, {}, "GET") == check.Response(401, {"www-authenticate": "Bearer x"}, b"no")

    answers.append(urllib.error.URLError("name not known"))
    with pytest.raises(check.RegistryError, match=f"{HOST}: .*name not known"):
        check.send(V2, {}, "GET")


def test_send_refuses_anything_but_https() -> None:
    """A realm is the registry's word; a plain-HTTP one would send the request in clear."""
    with pytest.raises(check.RegistryError, match="not HTTPS"):
        check.send(f"http://{HOST}/auth", {}, "GET")
