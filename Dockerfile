# syntax=docker/dockerfile:1
# Lakana: one image for the server, workers and first-run setup.
# Build context: run these two commands first, from the repo root (the second writes every
# third-party package with its hashes from uv.lock; pip installs nothing that does not match):
#   uv build --all-packages -o dist
#   uv export --frozen --no-dev --all-packages --no-emit-workspace -o dist/requirements.txt

# Base image: pinned by tag and digest; Dependabot bumps the two together.
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini \
 && rm -rf /var/lib/apt/lists/*
COPY dist/ /wheels/
RUN python -m venv /opt/lakana \
 && /opt/lakana/bin/pip install --require-hashes --no-deps -r /wheels/requirements.txt \
 && /opt/lakana/bin/pip install --no-deps /wheels/*.whl \
 && /opt/lakana/bin/pip check \
 && /opt/lakana/bin/pip uninstall -y pip

# uv, for the Python assets' venvs. MIT OR Apache-2.0. Pinned by tag and digest, in a stage
# of its own: Dependabot's docker ecosystem reads `FROM` lines but not the image of a
# `COPY --from=<image>` (dependabot-core #5103), so a bare COPY would never get an update PR.
# Dependabot bumps the tag and the digest together; by hand, use `docker buildx imagetools inspect`.
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ENV TMPDIR=/var/tmp/lakana \
    HOME=/home/lakana \
    PATH=/opt/lakana/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    LAKANA_HOST=0.0.0.0 \
    LAKANA_PORT=8000
# Directories that named volumes inherit owner and mode from on first use: the worker's cache
# directory (its mount point only; nothing is created inside it, because Docker copies the image's
# content into a new volume at the first mount and two workers starting together would both copy
# and the second would fail with "mkdir: file exists" - the worker makes `attempts` itself), the
# launcher's socket directory
# (its group is the worker's; set-group-id keeps the socket and token in that group, sticky stops
# the worker from renaming or deleting them), the launcher's own state, the egress proxy's key
# (set-group-id: the key the launcher writes as root belongs to group 10001, which the proxy runs
# in) and the mount point of the task work volume in the launcher, whose first mount gives the
# fresh volume the owner and mode the worker needs of its attempt directory (the worker's own
# mount point is inside its cache volume, where nothing may be created).
RUN groupadd --system --gid 10001 lakana \
 && useradd --system --uid 10001 --gid lakana --no-create-home --home-dir /home/lakana --shell /usr/sbin/nologin lakana \
 && mkdir -p /var/tmp/lakana /home/lakana/.cache/lakana-worker \
 && chown -R lakana:lakana /home/lakana /var/tmp/lakana \
 && chmod 0700 /home/lakana/.cache/lakana-worker \
 && install -d -o 0 -g 10001 -m 0770 /run/lakana-launcher \
 && chmod 3770 /run/lakana-launcher \
 && install -d -o 0 -g 0 -m 0700 /var/lib/lakana-launcher \
 && install -d -o 0 -g 10001 -m 2750 /run/lakana-egress \
 && install -d -o 10001 -g 10001 -m 0700 /var/lib/lakana-task-work
# No pip in the image: nothing here installs with it (the assets' venvs are uv's), and the base
# image's copy vendors msgpack, urllib3 and setuptools (listed in pip/_vendor/bom.cdx.json, which
# Trivy reads) that lag their security fixes. ensurepip's bundled wheel holds the same copies.
RUN python -m pip uninstall -y --disable-pip-version-check --root-user-action=ignore pip \
 && rm -rf /usr/local/lib/python3.14/ensurepip/_bundled /usr/local/bin/pip \
 && ! python -I -c 'import pip' 2>/dev/null
# git and ssh fetch repositories for deploys; runtime packages only.
# zlib1g: CVE-2026-85091 (and CVE-2026-76844) are fixed in 1:1.3.dfsg+really1.3.1-1+deb13u1 from
# trixie-security, newer than the base digest above (checked 2026-11-08). Only the named package
# is upgraded, and the build fails below the fixed version; the line goes once a digest bump
# carries the fix (docs/agent/security.md, "Image scan"). Dockerfile.task does the same.
# libzstd1: CVE-2026-124851 is fixed in 1.5.7+dfsg-1+deb13u1 from trixie-security, likewise newer
# than the base digest above (checked 2026-12-04).
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client \
 && apt-get install -y --no-install-recommends --only-upgrade zlib1g \
 && apt-get install -y --no-install-recommends --only-upgrade libzstd1 \
 && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge 1:1.3.dfsg+really1.3.1-1+deb13u1 \
 && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libzstd1)" ge 1.5.7+dfsg-1+deb13u1 \
 && rm -rf /var/lib/apt/lists/*
# uv builds the venvs of Python assets: copied from the `uv` stage above. The worker's venv
# cache is private to uid 10001 (the worker refuses one that is not); a named volume mounted over
# it inherits that owner and mode on first use.
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=builder /opt/lakana /opt/lakana
COPY --from=builder /usr/bin/tini /usr/bin/tini
# The launcher holds the Docker socket, so it must not start on the venv above: every `.pth` file
# of a dependency would run in it before `main`. It runs from this copy of its own package (it
# imports only the standard library) with the base interpreter, `-I` (no environment, no user
# site) and `-S` (no site at all). The bundle's `launcher` service sets this as its command:
# launcher command: /usr/local/bin/python -I -S -c "import sys; sys.path.insert(0, '/opt/lakana-launcher'); from lakana_worker.launcher.__main__ import main; main()"
# The egress proxy reads the key that signs every build's egress and needs only the standard
# library too; the bundle's `egress` service runs it from the same copy:
# egress command: /usr/local/bin/python -I -S -c "import sys; sys.path.insert(0, '/opt/lakana-launcher'); from lakana_worker.launcher.egress import main; main()"
COPY --from=builder /opt/lakana/lib/python3.14/site-packages/lakana_worker/launcher/ /opt/lakana-launcher/lakana_worker/launcher/
RUN touch /opt/lakana-launcher/lakana_worker/__init__.py \
 && chmod -R go-w /opt/lakana-launcher
USER 10001:10001
RUN python -c "import duckdb; duckdb.connect().execute('INSTALL httpfs')"
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('LAKANA_PORT', '8000')}/healthz\", timeout=2)"]
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["lakana-server"]
