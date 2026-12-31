#!/usr/bin/env bash
set -euo pipefail
# How the how-to "Watch Lakana with a monitoring system" tries the metrics on a local instance.
# The runner (scripts/run_docs_examples.sh) runs the region below in bash, with the example's
# private HOME, and appends `--port <free port>`.

# docs:start start
LAKANA_METRICS__TOKEN=$(openssl rand -hex 32 | tee ~/lakana-metrics-token) lakana server start --local
# docs:end start
