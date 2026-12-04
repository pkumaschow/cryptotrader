#!/usr/bin/env bash
# cryptotrader-weekly-eval.sh — weekly stage-1 strategy evaluation.
#
# Snapshots production, proves the backtest harness still reproduces live
# trades, then measures every candidate strategy against the live baseline and
# the daily-EMA20 gate over the full history and the recent window. The full
# table goes to the tracking issue every week; a voice alert fires only when a
# candidate earns a staging trial or the evaluation could not be trusted.
#
# Exit codes: 0 = ran (verdict in the report), 2 = could not run or harness
# unfaithful.

set -uo pipefail

REPO="${CRYPTOTRADER_REPO:-$HOME/project/cryptotrader}"
ISSUE="${CRYPTOTRADER_EVAL_ISSUE:-}"
RECENT_DAYS="${CRYPTOTRADER_EVAL_RECENT_DAYS:-90}"
STATE_DIR="$HOME/.local/share/cryptotrader"
LOG_FILE="$STATE_DIR/weekly-eval.log"
REPORT_FILE="$STATE_DIR/weekly-eval-latest.txt"
NOTIFY_URL="${PAI_VOICE_URL:-http://localhost:31337/notify}"
VOICE_ID="${CRYPTOTRADER_VOICE_ID:-}"
PY=(uv run --python 3.11 --no-project python3)

mkdir -p "$STATE_DIR"
TIMESTAMP=$(date -Iseconds)
SNAP=$(mktemp --suffix=.db)
trap 'rm -f "$SNAP"' EXIT

notify() {
    curl -s -m 10 -X POST "$NOTIFY_URL" \
        -H "Content-Type: application/json" \
        -d "{\"message\": \"$1\", \"voice_id\": \"$VOICE_ID\", \"voice_enabled\": true}" \
        > /dev/null 2>&1
}

post_issue() {
    [[ -n "$ISSUE" ]] || return 0
    glab issue note "$ISSUE" -m "$1" > /dev/null 2>&1 \
        || echo "$TIMESTAMP  WARN  could not post to issue #$ISSUE" >> "$LOG_FILE"
}

fail() {
    printf 'CryptoTrader weekly evaluation — COULD NOT RUN\n\n  %s\n' "$1" > "$REPORT_FILE"
    echo "$TIMESTAMP  rc=2  $1" >> "$LOG_FILE"
    post_issue "$(printf '**Weekly evaluation could not run** (%s)\n\n%s' "$TIMESTAMP" "$1")"
    notify "CryptoTrader weekly strategy evaluation could not run."
    exit 2
}

cd "$REPO" 2>/dev/null || fail "repository not found at $REPO"

# A Persistent=true catch-up run can fire at login before wifi is up, so give
# the snapshot a few tries before calling it broken.
for attempt in 1 2 3 4; do
    "${PY[@]}" scripts/daily_check.py --keep-snapshot "$SNAP" > /dev/null 2>&1
    [[ -s "$SNAP" ]] && break
    (( attempt < 4 )) && sleep 60
done
[[ -s "$SNAP" ]] || fail "production snapshot failed after 4 attempts"

# Every number below is worthless if the replay no longer reproduces live trades.
VALIDATE=$("${PY[@]}" scripts/backtest.py --db "$SNAP" --validate 2>&1)
(( $? == 0 )) || fail "backtest harness no longer reproduces production: $(tail -n 1 <<<"$VALIDATE")"

EVAL=$("${PY[@]}" scripts/backtest_alt.py --db "$SNAP" --evaluate \
    --recent-days "$RECENT_DAYS" 2>&1) || fail "backtest_alt --evaluate failed: $(tail -n 1 <<<"$EVAL")"

printf '%s\n' "$EVAL" > "$REPORT_FILE"
echo "$TIMESTAMP  rc=0  $(grep '^VERDICT:' <<<"$EVAL")" >> "$LOG_FILE"
post_issue "$(printf '```\n%s\n```\nHarness: %s' "$EVAL" "$(tail -n 1 <<<"$VALIDATE")")"

VERDICT=$(grep '^VERDICT:' <<<"$EVAL" | cut -d' ' -f2-)
if [[ "$VERDICT" != "none" ]]; then
    notify "CryptoTrader weekly evaluation: a strategy earned a staging trial. ${VERDICT}."
fi
exit 0
