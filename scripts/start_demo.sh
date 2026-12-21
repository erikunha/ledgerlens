#!/usr/bin/env bash
# Start the public LedgerLens demo with the published synthetic data.
set -euo pipefail

host=127.0.0.1
port=55524
api_port=8011
db_port=55622
check_only=false
investigate=false
startup_attempts=90

usage() {
    printf '%s\n' 'Usage: scripts/start_demo.sh [--port PORT] [--api-port PORT] [--db-port PORT] [--check]
       scripts/start_demo.sh [--db-port PORT] investigate [investigation arguments]

Requires uv, the Supabase CLI and a running local Docker engine. The first run
can download Python, locked packages and the Supabase database image.
The public demo uses synthetic data and runs without provider keys.
The portal starts headless. Open the URL printed after the health checks.
Use --check to verify startup and exit. The database stays available for reuse.'
}

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

invalid() {
    printf '%s\n' "$*" >&2
    usage >&2
    exit 2
}

while (( $# )); do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --check) check_only=true; shift ;;
        --port|--api-port|--db-port)
            if [[ ! ${2:-} =~ ^[1-9][0-9]{0,4}$ ]] || (( $2 > 65535 )); then
                invalid "Supply a port from 1 to 65535 after $1."
            fi
            case "$1" in
                --port) port=$2 ;;
                --api-port) api_port=$2 ;;
                --db-port) db_port=$2 ;;
            esac
            shift 2
            ;;
        investigate) investigate=true; shift; break ;;
        *) invalid "Unknown argument: $1" ;;
    esac
done

if $check_only && $investigate; then
    invalid 'Use --check for the portal or investigate for the command-line review.'
fi

[[ "$port" != "$api_port" && "$port" != "$db_port" && "$api_port" != "$db_port" ]] ||
    invalid 'The portal, API and database need different ports.'

for program in docker supabase uv curl; do
    command -v "$program" >/dev/null || fail "Missing prerequisite: $program"
done

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
root=$(pwd -P)
# Namespace the database by checkout and port so another project stays separate.
read -r checkout_id _ < <(printf '%s\n' "$root" | cksum)
project="ledgerlens-public-demo-${checkout_id}-${db_port}"
runtime="$root/data/runtime/$project"

UV_PROJECT_ENVIRONMENT="$root/.venv" uv sync --locked --inexact --python 3.12 --extra app --extra api

if ! $investigate; then
    "$root/.venv/bin/python" - "$host" "$port" "$api_port" <<'PYTHON'
import socket
import sys

for port in map(int, sys.argv[2:]):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((sys.argv[1], port))
        except OSError as error:
            sys.exit(f"Port {port} is unavailable: {error}")
PYTHON
fi

bash scripts/start_demo_db.sh "$root/supabase/migrations" "$runtime" "$db_port" "$project"

db_url="postgresql://postgres@$host:$db_port/postgres?connect_timeout=30"
api_url="http://$host:$api_port"
portal_url="http://$host:$port"
launch=(
    env -i "PATH=$PATH" "HOME=$HOME" "LANG=${LANG:-C.UTF-8}"
    LEDGERLENS_OFFLINE=1 LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
    LEDGERLENS_ENV_FILE=/dev/null PGPASSWORD=postgres HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
    "LEDGERLENS_DATABASE_URL=$db_url" "SUPABASE_DB_URL=$db_url"
    "LEDGERLENS_RUNTIME_DIR=$runtime/app" "LEDGERLENS_LEDGER_DB=$runtime/ledger.ref.json"
    "LEDGERLENS_API_BASE_URL=$api_url"
)
python="$root/.venv/bin/python"
"${launch[@]}" "$python" -m ledgerlens.multiagent.runtime_db
printf 'Preparing the classic ledger. A first build can take several minutes.\n'
"${launch[@]}" "$python" -c 'from ledgerlens.config import get_settings; from ledgerlens.eval.dataset import build_sample_ledger; build_sample_ledger(get_settings().ledger_db)'
printf 'Checking the published recording snapshots and catalogs.\n'
"${launch[@]}" "$python" -m scripts.seed_recording_snapshots
"${launch[@]}" "$python" -m scripts.replay_store sync

if $investigate; then
    exec "${launch[@]}" "$root/.venv/bin/ledgerlens-investigate" "$@"
fi

api_pid=
portal_pid=
# shellcheck disable=SC2329  # Invoked by the EXIT trap.
clean_up() {
    for pid in "$api_pid" "$portal_pid"; do
        if [[ -n "$pid" ]]; then
            kill "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
        fi
    done
}
trap clean_up EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Only the two web processes can offer per-visitor keys. Preparation and CLI stay offline.
web=("${launch[@]}" "LEDGERLENS_OFFLINE=${LEDGERLENS_OFFLINE:-0}")
"${web[@]}" "$root/.venv/bin/ledgerlens-demo" --host "$host" --port "$api_port" &
api_pid=$!
"${web[@]}" LEDGERLENS_LOCAL_REVIEW=1 "$root/.venv/bin/streamlit" run app/langgraph_review.py \
    --server.address "$host" --server.port "$port" --server.headless true \
    --server.baseUrlPath '' --browser.gatherUsageStats false &
portal_pid=$!

servers_running() { kill -0 "$api_pid" 2>/dev/null && kill -0 "$portal_pid" 2>/dev/null; }
probe() { curl --noproxy '*' --fail --silent --max-time 1 "$1" >/dev/null; }

for (( attempt=0; attempt<startup_attempts; attempt++ )); do
    servers_running || fail 'A demo server exited during startup.'
    if probe "$api_url/openapi.json" && probe "$portal_url/_stcore/health"; then
        printf '\nLedgerLens portal: %s\nSimulator API: %s\n' "$portal_url" "$api_url"
        if $check_only; then
            exit 0
        fi
        printf 'Press Ctrl+C to stop the portal and API.\n'
        while servers_running; do sleep 1; done
        fail 'A demo server stopped. Run the same command to reopen it.'
    fi
    sleep 1
done
fail 'Timed out while checking the demo servers.'
