# ClusterFuzzLite's builder for the harnesses in fuzz/ (docs/agent/security.md, "Fuzzing"). The
# builder image brings Python, Atheris and PyInstaller; build.sh installs lakana-core's
# dependencies from uv.lock. Both images pinned by tag and digest; Dependabot refreshes them.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM gcr.io/oss-fuzz-base/base-builder-python:latest@sha256:01a73cbae6f5d707f3c9133234ae8000d627f8d9463083cd9dbd5685b61e1376
COPY --from=uv /uv /usr/local/bin/uv
# What goes into the context is listed in Dockerfile.dockerignore (the repository's own
# .dockerignore admits only the release wheels).
COPY . $SRC/lakana
WORKDIR $SRC/lakana
COPY .clusterfuzzlite/build.sh $SRC/
