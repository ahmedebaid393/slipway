#!/usr/bin/env bash
# risk-tier.sh <worktree>  -> line 1: Automated|Attested|Reviewed ; then "reason: file" lines
# Reviewed = a human must read the full diff. Nothing ever lowers a tier.
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/slipway-config.sh"
cd "$1" || exit 2
FILES=$(git diff --name-only "origin/$SLIPWAY_MERGE_TARGET...HEAD")
[ -z "$FILES" ] && { echo "Automated"; echo "no changes"; exit 0; }
reviewed_re='(^|/)migrations/|/guards?/|guard\.[jt]s$|permission|auth|token|secret|crypt|^\.github/|^\.aws/|^docker/|Dockerfile|release\.config\.[cm]?js|/router/.*guard'
hits=$(echo "$FILES" | grep -Ei "$reviewed_re" || true)
if [ -n "$hits" ]; then
  echo "Reviewed"; echo "$hits" | sed 's/^/full read needed: /'; exit 0
fi
non_trivial=$(echo "$FILES" | grep -Ev '\.md$|^docs/|(^|/)(test|tests|__tests__)/|\.(test|spec)\.[jt]s$' || true)
if [ -z "$non_trivial" ]; then echo "Automated"; echo "docs/tests only"; else echo "Attested"; echo "default: reviewer reads the report, diff on demand"; fi
