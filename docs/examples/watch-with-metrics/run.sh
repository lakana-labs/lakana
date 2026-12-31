#!/usr/bin/env bash
set -euo pipefail
# The commands of the how-to "Watch Lakana with a monitoring system". The page shows the regions;
# the lines between regions are the checks. Run by scripts/run_docs_examples.sh, which starts the
# local instance with the token of start.sh and sets EXAMPLE_DIR and WORK.
cd "$WORK"

# docs:start token
openssl rand -hex 32
# docs:end token

URL=$(lakana --output json profile list | python3 -c 'import json,sys; print(json.load(sys.stdin)["items"][0]["url"])')
# The worker reports a moment after the server answers, and one read of the metrics is kept for 10 s.
until curl -sf "$URL/readyz" >/dev/null; do sleep 0.5; done

# docs:start read
printf 'Authorization: Bearer %s\n' "$(cat ~/lakana-metrics-token)" | curl -s -H @- "$URL/metrics"
# docs:end read
answer=$(printf 'Authorization: Bearer %s\n' "$(cat ~/lakana-metrics-token)" | curl -sf -H @- "$URL/metrics")
grep -q '^lakana_work_queued{kind="interactive"} 0$' <<<"$answer"
grep -q '^lakana_workers{state="alive"} 1$' <<<"$answer"
[ "$(tail -n 1 <<<"$answer")" = "# EOF" ]
# The token opens nothing else, and nothing else opens the metrics.
refused() { printf 'Authorization: Bearer %s\n' "$1" | curl -s -o /dev/null -w '%{http_code}' -H @- "$URL$2"; }
[ "$(refused "$(cat ~/lakana-metrics-token)" /api/v1/environments)" = 401 ]
[ "$(refused "$(openssl rand -hex 32)" /metrics)" = 401 ]
