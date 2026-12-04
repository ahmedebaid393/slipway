#!/bin/sh
# Notification hook: macOS banner when Claude waits for you (a /slipway gate, a permission prompt).
# Also usable directly: slipway-notify.sh "PROJ-1234: PR approved" (used by slipway-watch).
if [ -n "${1:-}" ]; then
  msg=$(printf '%s' "$*" | cut -c1-180)
else
  msg=$(/usr/bin/python3 -I -c 'import json,sys; d=json.load(sys.stdin); print((d.get("message") or "Claude is waiting for you")[:180])' 2>/dev/null)
fi
[ -z "$msg" ] && msg="Claude is waiting for you"
/usr/bin/osascript -e "display notification \"$(printf '%s' "$msg" | tr -d '"\\')\" with title \"Claude Code\" sound name \"Glass\"" >/dev/null 2>&1
exit 0
