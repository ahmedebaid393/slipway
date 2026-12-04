#!/usr/bin/env bash
# make-sandbox.sh [N] [--remove]: build (or remove) the sandbox ticket ~/.slipway/SBX-<N> (default 1).
# Everything in it is made up. SBX is never a tracker key, and the guard denies any call that names an SBX key
# from writing outside ~/.slipway/SBX-<N>/ or /tmp: no git or GitHub writes, no tracker, no worktrees, no agents' PRs.
# It starts at gate 1 (intent + spec waiting for your review in slipway-ui). Rerun to reset it.
set -euo pipefail
N=1; REMOVE=0
for a in "$@"; do case $a in --remove) REMOVE=1 ;; [0-9]*) N=$a ;; *) echo "usage: make-sandbox.sh [N] [--remove]" >&2; exit 2 ;; esac; done
D="$HOME/.slipway/SBX-$N"
case $D in "$HOME"/.slipway/SBX-[0-9]*) ;; *) echo "refusing: $D is not a sandbox folder" >&2; exit 1 ;; esac
if [ -e "$D" ] && ! jq -e '.sandbox == true' "$D/state.json" >/dev/null 2>&1; then
  echo "refusing: $D exists but isn't marked as a sandbox; leaving it alone" >&2; exit 1
fi
if [ "$REMOVE" = 1 ]; then rm -rf -- "$D"; echo "removed $D"; exit 0; fi
rm -rf -- "$D"; mkdir -p "$D"
now=$(date -u +%FT%TZ)

cat > "$D/state.json" <<JSON
{"main":"SBX-$N","sandbox":true,"type":"feature","kind":"feat","stage":"refine","repos":["api"],"subtasks":[],
 "work":{},"gates":{"ticket":null,"plan":null},"blocked":null}
JSON

cat > "$D/context.md" <<'MD'
# Sandbox ticket context

## Ticket
- Key: SANDBOX, Story, priority Low, status To Do. Made up for testing slipway-ui; it is not in the tracker.
- Summary: Demo: add a GET /demo/version endpoint that returns the app version.
- Description: Support wants to see which version of the app is running without asking a developer.
MD

cat > "$D/refined.md" <<'MD'
# SANDBOX — Demo: add a GET /demo/version endpoint

## What needs to be done
Add a read-only endpoint that returns the running app version, so support can check it themselves.

1. **New route** `GET /demo/version` returns `{ "version": "<semver>" }` from `package.json`.
2. **No authentication**, because the version is not secret.
3. **Cached** for 60 seconds, so the route never reads the file on every call.

**Out of scope**
- A frontend page for it.
- Showing the git commit.

## Why it needs to be done
Support asks developers "which version is live?" several times a week.

## Acceptance Criteria
1. `GET /demo/version` returns 200 with `{ "version": "x.y.z" }`, matching `package.json`.
2. The route needs no token.
3. Two calls within 60 seconds read `package.json` only once.

## Open Questions
- [ ] Should the response also include the environment name (dev, staging, prod)?
MD

cat > "$D/spec.md" <<'MD'
# SANDBOX — spec

## Acceptance criteria in detail
| AC | Given | When | Then |
|---|---|---|---|
| 1 | the app runs version 1.2.3 | `GET /demo/version` | 200, body `{ "version": "1.2.3" }` |
| 2 | no Authorization header | `GET /demo/version` | 200, not 401 |
| 3 | two calls 10 s apart | both return | `package.json` was read once |

## Edge cases
- `package.json` has no `version` field: return 500 with a clear message.

## Non-functional
- Response time under 50 ms.
MD

printf '{"type":"gate","gate":"ticket","docs":["refined.md","spec.md"],"at":"%s"}\n' "$now" > "$D/pending.json"
printf '%s sandbox: SBX-%s created by make-sandbox.sh (made-up ticket for testing slipway-ui)\n%s refine: gate 1 waiting in slipway-ui\n' "$now" "$N" "$now" > "$D/log.md"
echo "created $D (gate 1 waiting). Open slipway-ui with its launch link, then #/SBX-$N/review"
