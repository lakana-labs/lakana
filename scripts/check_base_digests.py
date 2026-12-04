"""Fail when a base image digest of the shipped images has gone stale (#516).

`Dockerfile` (the server image) and `Dockerfile.task` (the task images) pin each base image by
tag and digest, and Dependabot's weekly ``docker`` update raises the digests. In 2026-10 it
opened no pull request for weeks, and the pinned ``python:3.14-slim`` carried a fixed CVE until
the image scan found it. This check notices that sooner, and without waiting for a CVE: for every
pinned ``FROM <image>:<tag>@sha256:<digest>`` it asks the registry where the tag points today. A
pin on the tag's current digest passes, however old: there is nothing newer to move to. A pin
behind its tag fails once its own image (the amd64 image's config ``created``) is older than
`MAX_AGE`; younger, it is Dependabot's weekly rhythm.

It uses only the standard library, so the job needs no environment for it, and reads each
registry anonymously (the bearer-token challenge of Docker Hub and ghcr.io). A registry that
cannot answer fails the run too: a check that passes when it cannot look is no check.

Usage: ``python3 scripts/check_base_digests.py``. Exit 0 when no pin is stale, 1 when one is or
a registry could not answer, 2 for a wrong call.
"""

from __future__ import annotations

import http.client
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DOCKERFILES = ("Dockerfile", "Dockerfile.task")
"""The images Lakana ships, both in the directory Dependabot's first ``docker`` entry reads."""

MAX_AGE = timedelta(days=21)
"""How old a pinned image may be once its tag has moved on.

Dependabot looks once a week, and its pull request may wait a few days for review: a pin is
normally at most two weeks old. Three weeks means at least one weekly update was missed.
"""

REQUEST_SECONDS = 30
"""The limit of one request."""

_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
"""Every manifest kind a registry may answer for a multi-platform tag or one image."""

_FROM = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?(?P<image>[^\s:@]+)"
    r":(?P<tag>[\w][\w.-]*)@(?P<digest>sha256:[0-9a-f]{64})(?:\s|$)",
    re.IGNORECASE,
)
"""A ``FROM`` line that pins an image by tag and digest.

The image name is one run without ``:`` or ``@``, so the pattern cannot backtrack; a registry
with a port (``host:5000/...``) is not read, and none is used.
"""

_DOCKER_HUB = "registry-1.docker.io"


@dataclass(frozen=True)
class Pin:
    """One base image pinned by tag and digest.

    Attributes
    ----------
    dockerfile
        The file, relative to the repository root.
    line
        The line number of its ``FROM``.
    image
        The image name as written (``python``, ``ghcr.io/astral-sh/uv``).
    tag
        The tag.
    digest
        The pinned digest, ``sha256:<hex>``.
    """

    dockerfile: str
    line: int
    image: str
    tag: str
    digest: str


@dataclass(frozen=True)
class Response:
    """A registry's answer.

    Attributes
    ----------
    status
        The HTTP status.
    headers
        The response headers, names in lower case.
    body
        The body.
    """

    status: int
    headers: Mapping[str, str]
    body: bytes


Transport = Callable[[str, dict[str, str], str], Response]
"""Sends one request (URL, headers, method) and returns the answer, whatever its status."""


class RegistryError(Exception):
    """A registry could not tell where a tag points or how old an image is."""


def parse_pins(text: str, dockerfile: str) -> list[Pin]:
    """Read the pinned base images of one Dockerfile.

    Parameters
    ----------
    text
        The Dockerfile's text.
    dockerfile
        Its path, for the messages.

    Returns
    -------
    list[Pin]
        Each ``FROM`` that names an image by tag and digest; a stage built on an earlier one
        is no pin.
    """
    pins = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = _FROM.match(line.strip())
        if match:
            pins.append(Pin(dockerfile, number, match["image"], match["tag"], match["digest"]))
    return pins


def read_pins(root: Path) -> list[Pin]:
    """Read the pinned base images of the shipped images.

    Parameters
    ----------
    root
        The repository root.

    Returns
    -------
    list[Pin]
        The pins of every file in `DOCKERFILES`, in order.
    """
    return [p for name in DOCKERFILES for p in parse_pins((root / name).read_text(), name)]


def registry_and_repository(image: str) -> tuple[str, str]:
    """Tell which registry serves an image and under which repository name.

    Parameters
    ----------
    image
        The image name as a ``FROM`` line writes it.

    Returns
    -------
    tuple[str, str]
        The registry host and the repository; a name without a host is Docker Hub's, and a
        bare one is an official image (``library/<name>``), as ``docker pull`` reads them.
    """
    first, _, rest = image.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, repository = first, rest
    else:
        host, repository = "docker.io", image
    if host == "docker.io":
        host = _DOCKER_HUB
        if "/" not in repository:
            repository = f"library/{repository}"
    return host, repository


def _challenge(header: str) -> dict[str, str]:
    """Read the parameters of a ``WWW-Authenticate: Bearer`` challenge.

    Parameters
    ----------
    header
        The header's value.

    Returns
    -------
    dict[str, str]
        Its ``realm``, ``service`` and whatever else it names; empty for another scheme.
    """
    scheme, _, params = header.partition(" ")
    if scheme.lower() != "bearer":
        return {}
    return dict(re.findall(r'(\w+)="([^"]*)"', params))


@dataclass
class Registry:
    """Reads tags and images from container registries, anonymously.

    Attributes
    ----------
    transport
        Sends one request; replaced in tests.
    """

    transport: Transport
    _tokens: dict[tuple[str, str], str] = field(default_factory=dict)

    def _get(self, host: str, repository: str, path: str, *, method: str = "GET") -> Response:
        """Ask a registry, fetching a pull token first when it answers with a challenge.

        Parameters
        ----------
        host
            The registry host.
        repository
            The repository the token is for.
        path
            The path after ``/v2/<repository>/``.
        method
            ``GET`` or ``HEAD``.

        Returns
        -------
        Response
            The answer, whatever its status.

        Raises
        ------
        RegistryError
            If the challenge or its token endpoint cannot be read.
        """
        url = f"https://{host}/v2/{repository}/{path}"
        headers = {"Accept": _ACCEPT}
        key = (host, repository)
        if key in self._tokens:
            headers["Authorization"] = f"Bearer {self._tokens[key]}"
        response = self.transport(url, headers, method)
        if response.status != 401 or key in self._tokens:
            return response
        params = _challenge(response.headers.get("www-authenticate", ""))
        if "realm" not in params:
            raise RegistryError(f"{host} refused {repository} without a bearer challenge")
        query = {"scope": f"repository:{repository}:pull"}
        if "service" in params:
            query = {"service": params["service"], **query}
        token_url = f"{params['realm']}?{urllib.parse.urlencode(query)}"
        answer = self.transport(token_url, {}, "GET")
        if answer.status != 200:
            raise RegistryError(f"{host} gave no pull token for {repository}: {answer.status}")
        body = json.loads(answer.body)
        self._tokens[key] = body.get("token") or body["access_token"]
        return self._get(host, repository, path, method=method)

    def _json(self, host: str, repository: str, path: str) -> dict:
        """Read one JSON document from a registry.

        Parameters
        ----------
        host
            The registry host.
        repository
            The repository.
        path
            The path after ``/v2/<repository>/``.

        Returns
        -------
        dict
            The document.

        Raises
        ------
        RegistryError
            If the registry answers anything but 200.
        """
        response = self._get(host, repository, path)
        if response.status != 200:
            raise RegistryError(f"{host}/{repository}/{path}: {response.status}")
        return json.loads(response.body)

    def current_digest(self, host: str, repository: str, tag: str) -> str:
        """Tell where a tag points today.

        Parameters
        ----------
        host
            The registry host.
        repository
            The repository.
        tag
            The tag.

        Returns
        -------
        str
            The digest of the tag's manifest (the multi-platform index, where there is one).

        Raises
        ------
        RegistryError
            If the registry does not know the tag or names no digest.
        """
        response = self._get(host, repository, f"manifests/{tag}", method="HEAD")
        digest = response.headers.get("docker-content-digest")
        if response.status != 200 or not digest:
            raise RegistryError(f"{host}/{repository}:{tag}: {response.status}")
        return digest

    def built(self, host: str, repository: str, digest: str) -> datetime:
        """Tell when an image was built.

        Parameters
        ----------
        host
            The registry host.
        repository
            The repository.
        digest
            The digest of an index or of one image's manifest.

        Returns
        -------
        datetime
            The ``created`` time of the linux/amd64 image's config.

        Raises
        ------
        RegistryError
            If the index has no linux/amd64 image or the config names no time.
        """
        manifest = self._json(host, repository, f"manifests/{digest}")
        if "manifests" in manifest:
            amd64 = [
                m
                for m in manifest["manifests"]
                if m.get("platform", {}).get("os") == "linux"
                and m.get("platform", {}).get("architecture") == "amd64"
            ]
            if not amd64:
                raise RegistryError(f"{host}/{repository}@{digest} has no linux/amd64 image")
            manifest = self._json(host, repository, f"manifests/{amd64[0]['digest']}")
        config = self._json(host, repository, f"blobs/{manifest['config']['digest']}")
        if "created" not in config:
            raise RegistryError(f"{host}/{repository}@{digest}: its config names no build time")
        created = datetime.fromisoformat(config["created"].replace("Z", "+00:00"))
        return created if created.tzinfo else created.replace(tzinfo=UTC)


def find_stale(pins: Sequence[Pin], registry: Registry, now: datetime) -> list[str]:
    """Find the pins whose tag moved on while their image grew older than `MAX_AGE`.

    Parameters
    ----------
    pins
        The pins to check.
    registry
        Reads the registries.
    now
        The current time.

    Returns
    -------
    list[str]
        One message per stale pin, in the order of `pins`.

    Raises
    ------
    RegistryError
        If a registry cannot tell where a tag points or how old a pinned image is.
    """
    current: dict[tuple[str, str, str], str] = {}
    built: dict[tuple[str, str, str], datetime] = {}
    problems = []
    for pin in pins:
        host, repository = registry_and_repository(pin.image)
        tag = (host, repository, pin.tag)
        try:
            if tag not in current:
                current[tag] = registry.current_digest(*tag)
            if current[tag] == pin.digest:
                continue
            image = (host, repository, pin.digest)
            if image not in built:
                built[image] = registry.built(*image)
        except RegistryError as error:
            raise RegistryError(
                f"{pin.dockerfile}:{pin.line}: {pin.image}:{pin.tag}: {error}"
            ) from error
        age = now - built[image]
        if age > MAX_AGE:
            problems.append(
                f"{pin.dockerfile}:{pin.line}: {pin.image}:{pin.tag} is pinned to {pin.digest}, "
                f"built {built[image]:%Y-%m-%d} ({age.days} days ago); the tag now points to "
                f"{current[tag]}. Dependabot's docker update should have raised it: see "
                'docs/agent/security.md, "Image scan".'
            )
    return problems


def send(url: str, headers: dict[str, str], method: str) -> Response:
    """Send one request over HTTPS.

    The headers are not sent on to a redirect's target, so a registry's token never reaches
    the storage a blob is redirected to.

    Parameters
    ----------
    url
        The URL.
    headers
        The request headers.
    method
        ``GET`` or ``HEAD``.

    Returns
    -------
    Response
        The answer; an HTTP error status is an answer too.

    Raises
    ------
    RegistryError
        If the registry cannot be reached.
    """
    if not url.startswith("https://"):
        raise RegistryError(f"refusing a request that is not HTTPS: {url}")
    request = urllib.request.Request(url, method=method)
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_SECONDS) as answer:  # nosec B310 # nosemgrep: dynamic-urllib-use-detected -- https only, checked above
            return Response(
                answer.status, {k.lower(): v for k, v in answer.headers.items()}, answer.read()
            )
    except urllib.error.HTTPError as error:
        return Response(error.code, {k.lower(): v for k, v in error.headers.items()}, error.read())
    except (OSError, http.client.HTTPException) as error:
        raise RegistryError(f"{urllib.parse.urlsplit(url).netloc}: {error}") from error


def main(argv: Sequence[str], *, transport: Transport = send, now: datetime | None = None) -> int:
    """Run from the command line.

    Parameters
    ----------
    argv
        The arguments after the program name: none.
    transport
        Sends one request; replaced in tests.
    now
        The current time; replaced in tests.

    Returns
    -------
    int
        The exit status.
    """
    if argv:
        print("usage: python3 scripts/check_base_digests.py", file=sys.stderr)
        return 2
    pins = read_pins(ROOT)
    try:
        problems = find_stale(pins, Registry(transport), now or datetime.now(UTC))
    except RegistryError as error:
        print(f"Could not check the base image digests: {error}", file=sys.stderr)
        return 1
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(
        f"{len(pins)} base image digest(s) checked: none is behind its tag "
        f"with an image over {MAX_AGE.days} days old."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
