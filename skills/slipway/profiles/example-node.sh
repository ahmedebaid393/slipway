# example-node.sh — Example Slipway verification profile for a Node.js / TypeScript repository.
# Copy this file to your profiles directory, adapt commands to mirror your repository's CI checks,
# and set repos[].profile in ~/.claude/slipway.json to point to your copy.
#
# Execution lifecycle:
#   - `slipway worktree` runs setup() once when initializing a new ticket worktree.
#   - `slipway verify` sources this file inside the repository/worktree and runs prepare() + steps.
#
# Step format: "name|command|mode"
#   mode = hard (must exit 0) | soft (warning only, non-blocking)

# Initialize a fresh worktree (no node_modules or untracked local files exist yet)
setup() {
  npm ci
  # npm ci installs git hooks (e.g. Husky prepare). Copy a local env file only if checks require it,
  # and never copy files holding production credentials you do not want headless agents to read:
  # [ -f "$SRC/.env.local" ] && cp "$SRC/.env.local" "$WT/.env.local"
}

# Ensure dependencies are ready before running verification steps
prepare() {
  [ -d node_modules ] || npm ci
}

# Full verification suite run at the end of implementation and before PR creation
FULL_STEPS=(
  "audit|npm audit --omit=dev|soft"
  "lint|npm run lint|hard"
  "test|npm test|hard"
  "build|npm run build|hard"
)

# Fast inner loop (`slipway verify --changed`) targeting files modified vs origin/<merge target>
# $CHANGED contains space-separated matching file paths.
CHANGED_GLOB='\.(ts|tsx|js|mjs|vue)$'
changed_steps() {
  CHANGED_STEPS=(
    "lint changed|npx eslint $CHANGED|hard"
    "test|npm test|hard"
  )
}

# Suites that bind local network ports cannot run inside the macOS Seatbelt sandbox.
# Declare them here so `slipway verify --unsandboxed` executes them outside the sandbox.
UNSANDBOXED_STEPS=()
SANDBOX_SKIP_FIND=''

# Comma-separated checks intentionally omitted from local verification (surfaced in review reports)
NOT_CHECKED="end-to-end tests"
