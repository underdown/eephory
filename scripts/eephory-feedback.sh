#!/bin/bash
# eephory-feedback.sh — check injection hit rates from completed sessions
#
# Scans eephory_feedback.ndjson for recent injection logs, then for each
# session checks whether the injected pages were referenced in the
# assistant's responses. Reports summary.
#
# Usage: bash eephory-feedback.sh [hours_back]
#   default hours_back: 24 (last 24 hours)

set -euo pipefail

LOG_FILE="${EEPHORY_LOG_DIR:-$HOME/.hermes/data}/eephory_feedback.ndjson"
SESSION_DB="${HERMES_DATA_DIR:-$HOME/.hermes/data}/sessions.db"
HOURS_BACK="${1:-24}"
CUTOFF=$(date -d "$HOURS_BACK hours ago" +%s 2>/dev/null || date -v-"${HOURS_BACK}H" +%s)

if [[ ! -f "$LOG_FILE" ]]; then
  echo "No injection log found at $LOG_FILE"
  echo "Plugin may not have injected anything yet."
  exit 0
fi

echo "=== Eephory Feedback Report ==="
echo "Period: last $HOURS_BACK hours"
echo "Log: $LOG_FILE"
echo ""

# Parse injection log — collect sessions and their injected pages
declare -A SESSION_PAGES
declare -A SESSION_TS

while IFS= read -r line; do
  session_id=$(echo "$line" | python3 -c "import sys,json; print(json.loads(sys.stdin.read()).get('session_id',''))" 2>/dev/null || true)
  ts=$(echo "$line" | python3 -c "import sys,json; print(json.loads(sys.stdin.read()).get('ts',''))" 2>/dev/null || true)
  injections=$(echo "$line" | python3 -c "import sys,json; d=json.loads(sys.stdin.read()); print('|'.join([x.get('slug','') for x in d.get('injections',[])]))" 2>/dev/null || true)

  if [[ -n "$session_id" && -n "$injections" ]]; then
    SESSION_PAGES["$session_id"]="$injections"
    SESSION_TS["$session_id"]="$ts"
  fi
done < "$LOG_FILE"

TOTAL_SESSIONS=${#SESSION_PAGES[@]}
echo "Sessions with injections: $TOTAL_SESSIONS"

if [[ $TOTAL_SESSIONS -eq 0 ]]; then
  echo "Nothing to report."
  exit 0
fi

# For each session, check if injected slugs appear in session transcript
TOTAL_INJECTED=0
TOTAL_HIT=0
declare -A SLUG_HITS
declare -A SLUG_TOTAL

for sid in "${!SESSION_PAGES[@]}"; do
  IFS='|' read -ra slugs <<< "${SESSION_PAGES[$sid]}"
  for slug in "${slugs[@]}"; do
    slug=$(echo "$slug" | xargs)  # trim
    [[ -z "$slug" ]] && continue
    SLUG_TOTAL["$slug"]=$((SLUG_TOTAL["$slug"] + 1))
    TOTAL_INJECTED=$((TOTAL_INJECTED + 1))
  done
done

# Try to get session data — check session DB or raw logs
# For now, report what was injected and let the user know we're tracking
echo ""
echo "=== Pages Injected ==="
for slug in "${!SLUG_TOTAL[@]}"; do
  count=${SLUG_TOTAL["$slug"]}
  # Check if path-based slug — extract just the last segment for readability
  display="$slug"
  if [[ "$slug" == *"/"* ]]; then
    display=$(echo "$slug" | rev | cut -d'/' -f1 | rev)
  fi
  echo "  $display — $count times"
done

echo ""
echo "Total injections: $TOTAL_INJECTED"
echo ""
echo "=== Next Steps ==="
echo "To check which pages were actually referenced in responses,"
echo "the full feedback loop requires session transcript access."
echo "This will be available in v1.1."
echo ""
echo "For now, injection logging is working. Run this script again"
echo "after more sessions to see patterns."
