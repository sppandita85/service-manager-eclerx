#!/usr/bin/env bash
#
# Deploy — CD stage 4. Also does the code half of the rollback in stage 6.
#
# Process supervision is nohup + a PID file, not launchd. The deploy directory is
# a releases/<timestamp> tree with a `current` symlink, so rolling back is
# repointing the symlink at the previous release and restarting — no re-checkout,
# no reliance on git state on the deploy side.
#
#   $DEPLOY_ROOT/
#     releases/20260805T081500Z/   <- a full copy of the repo at that commit
#     releases/20260805T093000Z/
#     current -> releases/20260805T093000Z
#     previous -> releases/20260805T081500Z
#     run/streamlit.pid
#     logs/streamlit.log
#
# Usage:
#   scripts/deploy.sh deploy            # sync this checkout into a new release and start it
#   scripts/deploy.sh rollback          # repoint `current` at `previous` and restart
#   scripts/deploy.sh stop
#   scripts/deploy.sh status
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# shellcheck disable=SC1090
[[ -f "$REPO_ROOT/.env" ]] && set -a && source "$REPO_ROOT/.env" && set +a

DEPLOY_ROOT="${DEPLOY_ROOT:-$HOME/deploys/service-manager-eclerx}"
STREAMLIT_PORT="${STREAMLIT_PORT:-8501}"
STREAMLIT_HEALTH_PATH="${STREAMLIT_HEALTH_PATH:-/_stcore/health}"
HEALTH_URL="http://localhost:${STREAMLIT_PORT}${STREAMLIT_HEALTH_PATH}"
HEALTH_TIMEOUT_S="${HEALTH_TIMEOUT_S:-90}"
KEEP_RELEASES="${KEEP_RELEASES:-5}"

RELEASES_DIR="$DEPLOY_ROOT/releases"
CURRENT_LINK="$DEPLOY_ROOT/current"
PREVIOUS_LINK="$DEPLOY_ROOT/previous"
RUN_DIR="$DEPLOY_ROOT/run"
LOG_DIR="$DEPLOY_ROOT/logs"
PID_FILE="$RUN_DIR/streamlit.pid"
LOG_FILE="$LOG_DIR/streamlit.log"

log() { printf '[deploy] %s\n' "$*"; }

summary() {
    [[ -n "${GITHUB_STEP_SUMMARY:-}" ]] && printf '%s\n' "$*" >> "$GITHUB_STEP_SUMMARY"
    return 0
}

is_running() {
    [[ -f "$PID_FILE" ]] || return 1
    local pid
    pid="$(cat "$PID_FILE")"
    [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

stop_app() {
    if ! is_running; then
        log "no running process recorded in $PID_FILE"
        # A previous release may have been started outside this script, or the PID
        # file lost. Anything still holding the port would block the new process
        # from binding, so clear it.
        local squatter
        squatter="$(lsof -nP -iTCP:"$STREAMLIT_PORT" -sTCP:LISTEN -t 2>/dev/null || true)"
        if [[ -n "$squatter" ]]; then
            log "port $STREAMLIT_PORT held by PID(s) $squatter with no PID file — stopping"
            # shellcheck disable=SC2086
            kill $squatter 2>/dev/null || true
            sleep 2
        fi
        rm -f "$PID_FILE"
        return 0
    fi

    local pid
    pid="$(cat "$PID_FILE")"
    log "stopping PID $pid"
    kill "$pid" 2>/dev/null || true

    for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.5
    done

    if kill -0 "$pid" 2>/dev/null; then
        log "PID $pid ignored SIGTERM, sending SIGKILL"
        kill -9 "$pid" 2>/dev/null || true
        sleep 1
    fi

    rm -f "$PID_FILE"
    log "stopped"
}

start_app() {
    local release
    release="$(readlink "$CURRENT_LINK")"
    [[ -d "$release" ]] || { log "FATAL: $CURRENT_LINK does not point at a directory"; exit 1; }

    mkdir -p "$RUN_DIR" "$LOG_DIR"

    local python="$release/.venv/bin/python"
    [[ -x "$python" ]] || python="$REPO_ROOT/.venv/bin/python"
    [[ -x "$python" ]] || { log "FATAL: no virtualenv found for $release"; exit 1; }

    log "starting from $release with $python"
    (
        cd "$release"
        # unset RUNNER_TRACKING_ID: when this script runs inside a GitHub Actions
        # job (cd.yml), the runner injects that variable into every process the job
        # starts and kills anything still carrying it once the job completes —
        # nohup only blocks SIGHUP, it does not protect against this. Stripping it
        # before backgrounding is what lets the deployed app outlive the CD run
        # that started it. No effect when run by hand outside a job.
        env -u RUNNER_TRACKING_ID \
            PYTHONPATH="$release" nohup "$python" -m streamlit run app/main.py \
            --server.port "$STREAMLIT_PORT" \
            --server.headless true \
            --server.fileWatcherType none \
            >> "$LOG_FILE" 2>&1 &
        echo $! > "$PID_FILE"
    )
    log "started PID $(cat "$PID_FILE"), logging to $LOG_FILE"
}

wait_for_health() {
    log "waiting up to ${HEALTH_TIMEOUT_S}s for $HEALTH_URL"
    local deadline=$((SECONDS + HEALTH_TIMEOUT_S))
    while (( SECONDS < deadline )); do
        if ! is_running; then
            log "FATAL: the process exited during startup. Last 30 log lines:"
            tail -n 30 "$LOG_FILE" || true
            return 1
        fi
        if curl -fsS --max-time 3 "$HEALTH_URL" >/dev/null 2>&1; then
            log "healthy after $((SECONDS - (deadline - HEALTH_TIMEOUT_S)))s"
            return 0
        fi
        sleep 2
    done
    log "FATAL: health check did not pass within ${HEALTH_TIMEOUT_S}s. Last 30 log lines:"
    tail -n 30 "$LOG_FILE" || true
    return 1
}

prune_releases() {
    local count
    count="$(find "$RELEASES_DIR" -maxdepth 1 -mindepth 1 -type d | wc -l | tr -d ' ')"
    (( count > KEEP_RELEASES )) || return 0

    local keep_current keep_previous
    keep_current="$(readlink "$CURRENT_LINK" 2>/dev/null || echo '')"
    keep_previous="$(readlink "$PREVIOUS_LINK" 2>/dev/null || echo '')"

    find "$RELEASES_DIR" -maxdepth 1 -mindepth 1 -type d | sort | head -n "-$KEEP_RELEASES" |
        while read -r old; do
            [[ "$old" == "$keep_current" || "$old" == "$keep_previous" ]] && continue
            log "pruning old release $(basename "$old")"
            rm -rf "$old"
        done
}

do_deploy() {
    mkdir -p "$RELEASES_DIR" "$RUN_DIR" "$LOG_DIR"

    local stamp release
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    release="$RELEASES_DIR/$stamp"

    log "syncing $REPO_ROOT -> $release"
    mkdir -p "$release"
    rsync -a --delete \
        --exclude '.git/' \
        --exclude '.venv/' \
        --exclude '__pycache__/' \
        --exclude '.pytest_cache/' \
        --exclude '.ruff_cache/' \
        --exclude 'backups/' \
        --exclude 'logs/' \
        --exclude 'run/' \
        "$REPO_ROOT/" "$release/"

    # .env is gitignored, so it is not in the checkout the runner produced. The
    # deployed app needs one; carry the machine's forward.
    if [[ -f "$REPO_ROOT/.env" ]]; then
        cp "$REPO_ROOT/.env" "$release/.env"
    elif [[ -f "$DEPLOY_ROOT/.env" ]]; then
        cp "$DEPLOY_ROOT/.env" "$release/.env"
    else
        log "WARNING: no .env found; the app will fall back to config.py defaults"
    fi

    # Each release gets its own virtualenv so a rollback restores that release's
    # dependencies too, not just its code.
    log "building virtualenv for $stamp"
    python3.11 -m venv "$release/.venv" 2>/dev/null || python3 -m venv "$release/.venv"
    "$release/.venv/bin/python" -m pip install --quiet --upgrade pip
    "$release/.venv/bin/python" -m pip install --quiet -r "$release/requirements.txt"

    stop_app

    if [[ -L "$CURRENT_LINK" ]]; then
        ln -sfn "$(readlink "$CURRENT_LINK")" "$PREVIOUS_LINK"
        log "previous -> $(basename "$(readlink "$PREVIOUS_LINK")")"
    fi
    ln -sfn "$release" "$CURRENT_LINK"
    log "current -> $stamp"

    start_app
    wait_for_health || return 1

    prune_releases
    summary "- Deployed release \`$stamp\` — healthy at $HEALTH_URL"
    log "deploy complete"
}

do_rollback() {
    if [[ ! -L "$PREVIOUS_LINK" ]]; then
        log "FATAL: no previous release to roll back to"
        return 1
    fi
    local target rolled_back_from
    target="$(readlink "$PREVIOUS_LINK")"
    rolled_back_from="$(readlink "$CURRENT_LINK" 2>/dev/null || echo '')"

    if [[ "$target" == "$rolled_back_from" ]]; then
        log "FATAL: previous and current are the same release — nothing to roll back to"
        return 1
    fi
    log "rolling back to $(basename "$target")"

    stop_app
    ln -sfn "$target" "$CURRENT_LINK"
    # Swap, so the release we just abandoned becomes the rollback target. Without
    # this, previous still points at what current now is and a second rollback
    # would silently do nothing.
    if [[ -n "$rolled_back_from" ]]; then
        ln -sfn "$rolled_back_from" "$PREVIOUS_LINK"
    fi
    start_app
    wait_for_health || return 1

    summary "- Rolled back to release \`$(basename "$target")\`"
    log "rollback complete"
}

do_status() {
    echo "deploy root : $DEPLOY_ROOT"
    echo "current     : $(readlink "$CURRENT_LINK" 2>/dev/null || echo 'none')"
    echo "previous    : $(readlink "$PREVIOUS_LINK" 2>/dev/null || echo 'none')"
    if is_running; then
        echo "process     : running, PID $(cat "$PID_FILE")"
    else
        echo "process     : not running"
    fi
    echo -n "health      : "
    curl -fsS --max-time 3 "$HEALTH_URL" 2>/dev/null || echo "no response"
    echo
}

case "${1:-deploy}" in
    deploy)   do_deploy ;;
    rollback) do_rollback ;;
    stop)     stop_app ;;
    start)    start_app; wait_for_health ;;
    status)   do_status ;;
    *) echo "usage: $0 {deploy|rollback|stop|start|status}" >&2; exit 2 ;;
esac
