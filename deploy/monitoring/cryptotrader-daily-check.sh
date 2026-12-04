#!/usr/bin/env bash
# cryptotrader-daily-check.sh — run the production invariant check once a day
# and alert only when something is actually wrong.
#
# Deliberately NOT a daily prose report. A report you have to read every morning
# is how six weeks of bag-holding went unnoticed; assertions that stay silent
# until they fail are how you find out the same day.
#
# Exit codes from daily_check.py: 0 = all clear, 1 = failure(s), 2 = could not run.
# "Could not run" alerts too — a checker that dies quietly is worse than none.

set -uo pipefail

REPO="${CRYPTOTRADER_REPO:-$HOME/project/cryptotrader}"
SSH_HOST="${CRYPTOTRADER_SSH_HOST:-}"
WAIT_BUDGET="${CRYPTOTRADER_WAIT_SECS:-180}"
STATE_DIR="$HOME/.local/share/cryptotrader"
STATE_FILE="$STATE_DIR/daily-check-state.txt"
LOG_FILE="$STATE_DIR/daily-check.log"
JSON_FILE="$STATE_DIR/daily-check.json"
REPORT_FILE="$STATE_DIR/daily-check-latest.txt"
PAI_VOICE_URL="${PAI_VOICE_URL:-http://localhost:31337/notify}"
VOICE_ID="${CRYPTOTRADER_VOICE_ID:-}"

mkdir -p "$STATE_DIR"
TIMESTAMP=$(date -Iseconds)

notify() {
    curl -s -X POST "$PAI_VOICE_URL" \
        -H "Content-Type: application/json" \
        -d "{\"message\": \"$1\", \"voice_id\": \"$VOICE_ID\", \"voice_enabled\": true}" \
        > /dev/null 2>&1
}

cd "$REPO" 2>/dev/null || {
    echo "$TIMESTAMP  ERROR  repo not found at $REPO" >> "$LOG_FILE"
    notify "CryptoTrader daily check could not run: repository not found."
    exit 2
}

# The timer is Persistent=true, so a day missed while the machine was off fires
# the moment the user session starts at login — before NetworkManager has
# finished bringing up wifi. Eight of the first thirteen runs died exactly there
# ("Network is unreachable") and alerted as "could not run", which trains you to
# ignore the alert that matters.
#
# A --user unit cannot fix this by ordering itself After=network-online.target:
# that target does not exist in the user manager. It resolves to not-found and
# is silently ignored, so the dependency would look right and do nothing.
# Verified: `systemctl --user list-units --all` shows network-online.target
# not-found/inactive. Fedora hits the same wall and ships a polling helper
# (podman-user-wait-network-online.service) rather than a real ordering edge.
#
# So poll here, and poll the thing the check actually needs — the trading host
# answering SSH — rather than merely a link being up. Costs one probe (~0s) on
# a normal 08:47 run when the network is already there.
probe_host() {
    # 0 = reachable · 1 = transient transport failure, worth retrying
    # 2 = anything else, which waiting will not heal
    local err rc
    err=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$SSH_HOST" true 2>&1)
    rc=$?
    [[ $rc -eq 0 ]] && return 0
    grep -qiE 'network is unreachable|no route to host|connection refused|connection timed out|temporary failure in name resolution|name or service not known|operation timed out' <<<"$err" && return 1
    return 2
}

if [[ -n "$SSH_HOST" ]]; then
    WAITED=0
    DEADLINE=$(( SECONDS + WAIT_BUDGET ))
    while true; do
        probe_host
        PROBE=$?
        (( PROBE == 0 || PROBE == 2 )) && break
        if (( SECONDS >= DEADLINE )); then
            echo "$TIMESTAMP  rc=2  host unreachable after ${WAIT_BUDGET}s" >> "$LOG_FILE"
            printf 'CryptoTrader daily check — COULD NOT RUN\n\n  host unreachable after %ss\n' \
                "$WAIT_BUDGET" > "$REPORT_FILE"
            echo "broken" > "$STATE_FILE"
            notify "CryptoTrader daily check could not run. The bot is unchecked today."
            exit 2
        fi
        WAITED=1
        sleep 10
    done
    (( WAITED )) && echo "$TIMESTAMP  waited $SECONDS s for host" >> "$LOG_FILE"
fi

OUTPUT=$(uv run --python 3.11 --no-project python3 scripts/daily_check.py --json "$JSON_FILE" 2>&1)
RC=$?

printf '%s\n' "$OUTPUT" > "$REPORT_FILE"
echo "$TIMESTAMP  rc=$RC" >> "$LOG_FILE"
printf '%s\n' "$OUTPUT" | sed 's/^/    /' >> "$LOG_FILE"

LAST_STATE="ok"
[[ -f "$STATE_FILE" ]] && LAST_STATE=$(cat "$STATE_FILE")

case "$RC" in
    0) STATE="ok" ;;
    1) STATE="fail" ;;
    *) STATE="broken" ;;
esac
echo "$STATE" > "$STATE_FILE"

# Alert on every failing day, not only on state change: an unresolved ledger
# breach is still costing money on day three, and silence would imply it healed.
case "$STATE" in
    fail)
        COUNT=$(printf '%s\n' "$OUTPUT" | grep -c '^  \[FAIL\]')
        NAMES=$(printf '%s\n' "$OUTPUT" | awk '/^  \[FAIL\]/ {printf "%s ", $2}')
        notify "CryptoTrader daily check failed: ${COUNT} problem(s) — ${NAMES}"
        ;;
    broken)
        notify "CryptoTrader daily check could not run. The bot is unchecked today."
        ;;
    ok)
        [[ "$LAST_STATE" != "ok" ]] && notify "CryptoTrader daily check is clean again."
        ;;
esac

exit "$RC"
