#!/usr/bin/env bash
set -euo pipefail
# The commands of the how-to "Let an AI agent work with Lakana", and the proof that the agent acts
# as itself: a scripted program (agent.py, no model) calls the tools over HTTP with the token of a
# service account, runs a query and deploys, and the audit log has both under that account and that
# token. A second program with another token, on the same process at the same time, gets only what
# its own account may do. Run by scripts/run_docs_examples.sh, which starts the local instance and
# sets EXAMPLE_DIR and WORK.
cd "$WORK"
export COLUMNS=120

captured=$(mktemp)
serving=""
finish() {
  [ -z "$serving" ] || kill -TERM "$serving" 2>/dev/null || true
  rm -f "$captured"
}
trap finish EXIT

lakana load "$EXAMPLE_DIR/readings.csv" readings --env dev --yes >/dev/null
lakana load "$EXAMPLE_DIR/salaries.csv" salaries --env dev --yes >/dev/null
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
cd ~
lakana init analytics >/dev/null
cd analytics
git init -q
git add -A
git commit -q -m "Initial project"
lakana repo create analytics --kind local --url "$PWD" >/dev/null
commit=$(git rev-parse HEAD)

# docs:start account
lakana principal create coding-agent --type SERVICE_ACCOUNT
lakana grant create --principal coding-agent --role ANALYST --kind ENVIRONMENT --env dev
# docs:end account
# docs:start may-deploy
lakana grant create --principal coding-agent --action DEPLOY --kind ENVIRONMENT --env dev
# docs:end may-deploy
{
# docs:start token
lakana token issue coding-agent mcp
# docs:end token
} >"$captured"
key_id=$(sed -n 's/^Issued token \([A-Za-z0-9]*\) .*/\1/p' "$captured")
token=$(sed -n 's/^Token: //p' "$captured")

# The other account may query one of the two tables, and may not deploy.
lakana principal create guest-agent --type SERVICE_ACCOUNT >/dev/null
for action in READ_ENVIRONMENT SUBMIT_QUERY; do
  lakana grant create --principal guest-agent --action "$action" --kind ENVIRONMENT --env dev >/dev/null
done
lakana grant create --principal guest-agent --action READ_TABLE --kind TABLE --env dev \
  --namespace bronze --table readings >/dev/null
guest_token=$(lakana --output json token issue guest-agent mcp \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')

# The command of the page. The administrator's profile is in this home, and is not used.
url=$(lakana --output json profile list | python3 -c 'import json,sys; print(json.load(sys.stdin)["items"][0]["url"])')
# Start the command of a region of serve.sh on a port (0: a free one); what it prints goes to $WORK/REGION.log.
start_region() {
  local command
  command=$(sed -n "/docs:start $1\$/,/docs:end $1\$/{//!p}" "$EXAMPLE_DIR/serve.sh")
  bash -c "exec $command --port $2" 2>"$WORK/$1.log" &
  serving=$!
  for _ in $(seq 1 100); do
    ! grep -q '^Serving AI agents at ' "$WORK/$1.log" || return 0
    kill -0 "$serving" || { cat "$WORK/$1.log" >&2; return 1; }
    sleep 0.2
  done
  return 1
}
stop_region() {
  kill -TERM "$serving"
  wait "$serving" || true
  serving=""
}

export LAKANA_URL="$url"
start_region serve 0
unset LAKANA_URL
address=$(sed -n 's/^Serving AI agents at \(.*\)\. Press Ctrl-C to end\.$/\1/p' "$WORK/serve.log")

# docs:start health
curl -sS "${address%/mcp}/healthz"
# docs:end health
echo
test "$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$address")" = 401

# The guest asks for another commit: for the same one, the answer would be "already running" while the
# agent's deploy is under way, and would not show that the guest may not deploy.
other=$(git commit-tree -p "$commit" -m "Another commit" "$commit^{tree}")
AGENT_TOKEN=$guest_token python3 "$EXAMPLE_DIR/agent.py" "$address" "$other" >"$WORK/guest.json" &
guest=$!
AGENT_TOKEN=$token python3 "$EXAMPLE_DIR/agent.py" "$address" "$commit" >"$WORK/agent.json"
wait "$guest"
python3 - "$WORK/agent.json" "$WORK/guest.json" "$commit" <<'PY'
import json, sys
agent, guest = (json.load(open(path)) for path in sys.argv[1:3])
def tables(answers):
    return {row["namespace"] + "." + row["name"] for row in answers["list_tables"]["items"]}
assert {"bronze.readings", "bronze.salaries"} <= tables(agent), agent["list_tables"]
assert "refused" not in agent["describe_table"], agent["describe_table"]
assert len(agent["run_query"]["rows"]) == 2, agent["run_query"]
assert agent["deploy"]["id"], agent["deploy"]
assert tables(guest) == {"bronze.readings"}, guest["list_tables"]
assert len(guest["run_query"]["rows"]) == 2, guest["run_query"]
assert guest["describe_table"]["refused"], guest["describe_table"]
assert guest["deploy"]["refused"] == "permission_denied", guest["deploy"]
PY

# The tool answers before the deploy has ended, and the log gets the deploy when it has.
for _ in $(seq 1 150); do
  events=$(lakana --output json audit list --token-key-id "$key_id" --all)
  grep -Fq '"event_type": "DEPLOYED"' <<<"$events" && break
  sleep 0.2
done
# docs:start audit
lakana audit list --token-key-id "$key_id"
# docs:end audit
# The API names whose event each one is.
admin_token=$(lakana --output json token issue admin script | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
events=$(curl -sSf -H "Authorization: Bearer $admin_token" "$url/api/v1/audit-events?token_key_id=$key_id")
python3 - "$events" "$key_id" "$commit" <<'PY'
import json, sys
events, key_id, commit = json.loads(sys.argv[1])["items"], *sys.argv[2:]
assert {(e["principal_name"], e["token_key_id"]) for e in events} == {("coding-agent", key_id)}, events
kinds = [e["event_type"] for e in events]
assert kinds.count("QUERY_COMPLETED") == 1 and kinds.count("DEPLOYED") == 1, kinds
assert commit in json.dumps(next(e for e in events if e["event_type"] == "DEPLOYED")), events
PY
# Neither token is in what the process wrote.
if grep -Fq -e "$token" -e "$guest_token" "$WORK/serve.log"; then
  echo "a token is in the log of the MCP server" >&2
  exit 1
fi

# A revoked token ends the agent's access with its next request.
# docs:start revoke
lakana token revoke coding-agent "$key_id" --yes
# docs:end revoke
test "$(curl -sS -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $token" "$address")" = 401
stop_region

# Behind a proxy the server knows its public name, and no other that a page could bring.
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
start_region behind-a-proxy "$port"
grep -Fxq 'Serving AI agents at https://mcp.example.com/mcp. Press Ctrl-C to end.' "$WORK/behind-a-proxy.log"
for host in mcp.example.com=401 elsewhere.example=421; do
  test "$(curl -sS -o /dev/null -w '%{http_code}' -X POST -H "Host: ${host%=*}" "http://127.0.0.1:$port/mcp")" = "${host#*=}"
done
stop_region
