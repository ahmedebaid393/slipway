# example-node.sh: a repo profile for a Node project. Copy it, adapt the commands to your repo's CI, and point
# repos[].profile in ~/.claude/slipway.json at your copy. slipway-verify.sh sources it in the repo (or its worktree);
# worktree.sh runs setup() once in a fresh worktree.
# Steps: "name|command|mode", mode hard = must pass, soft = WARN only (like continue-on-error in CI).

# a fresh worktree has no node_modules and no gitignored local files
setup() {
  npm ci
  # the repo's git hooks (e.g. husky's "prepare" script) are installed by npm ci; copy a local env file only if
  # your checks need it, and never a file with secrets you don't want an agent to read
  # [ -f "$SRC/.env.local" ] && cp "$SRC/.env.local" "$WT/.env.local"
}

prepare() {
  [ -d node_modules ] || npm ci
}

FULL_STEPS=(
  "audit|npm audit --omit=dev|soft"
  "lint|npm run lint|hard"
  "test|npm test|hard"
  "build|npm run build|hard"
)

# --changed: a fast inner loop on the files changed vs origin/<merge target> ($CHANGED, space-separated)
CHANGED_GLOB='\.(ts|tsx|js|mjs|vue)$'
changed_steps() {
  CHANGED_STEPS=(
    "lint changed|npx eslint $CHANGED|hard"
    "test|npm test|hard"
  )
}

# Suites that bind a local port can't run in the agents' sandbox: list them here and slipway-verify.sh --unsandboxed
# runs them outside it (the coordinator does, not the implementer).
UNSANDBOXED_STEPS=()
SANDBOX_SKIP_FIND=''

NOT_CHECKED="end-to-end tests"
