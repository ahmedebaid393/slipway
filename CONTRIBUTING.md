# Contributing

[← back to the README](README.md)

If something surprised you, annoyed you, or saved your afternoon, open an issue or a PR.

## Changing it
1. Edit the files in this repo. Everything under `~/.claude` is a link to them.
2. Run the tests:
   - `bash skills/slipway/tests/guard-test.sh` (the guard: must end with `failed=0`), and `state-test.sh`, `verify-test.sh`, `install-test.sh`, `pr-snapshot-test.sh` next to it (all in a temporary HOME; none touches your `~/.slipway`);
   - `node --test dashboard/*.test.mjs` (slipway-ui; a temporary HOME and fake runs; needs `npm ci` and `npm run build` in `dashboard/` first);
   - `npm run typecheck` in `dashboard/` (the page is TypeScript).
3. Restart Claude Code. For slipway-ui, `slipway-dashboard --dev` (or `slipway-dashboard service install --dev`) restarts by itself while you work.
4. Open a PR.

Edits to `hooks/`, `settings/` and `~/.claude/slipway.json` ask for confirmation, even in normal sessions.

## Repo layout

| Path | Contents |
|---|---|
| `skills/` | `slipway` (the router, its `scripts/`, `prompts/`, `profiles/`, `settings/`, `templates/`, `tests/`) and the stages: `slipway-intake`, `intent`, `spec`, `plan-intent`, `slipway-implement`, `review-intent`, `slipway-pr`, `slipway-watch`, `slipway-fix-review`, `slipway-merge`, `slipway-status` ([guide](skills/slipway/README.md)) |
| `agents/` | the read-only reviewers `slipway-reviewer` and `slipway-verifier` |
| `hooks/` | the guard, the notification hook, the gateway key helper ([safety](hooks/README.md)) |
| `dashboard/`, `bin/slipway-dashboard` | slipway-ui: a Node server and a Vue 3 + TypeScript + PrimeVue + Tailwind page ([slipway-ui](dashboard/README.md)) |
| `security/` | guidance and patterns for the `security-guidance` plugin |
| `settings/` | the settings entries `install.sh` merges, and the allowlist of agents whose chats slipway-ui may read |
| `docs/` | [getting started](docs/getting-started.md), [onboarding](docs/onboarding.md), [for reviewers](docs/for-reviewers.md) |
| `install.sh` | the installer |

Dependencies are pinned in `dashboard/package-lock.json` and resolve from the public npm registry; run `npm audit --registry https://registry.npmjs.org/` when you change them. No secrets are stored in this repo.
