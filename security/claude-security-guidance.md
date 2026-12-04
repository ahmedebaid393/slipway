# Security guidance

Check every change against these rules, the target repo's own `AGENTS.md` / `CLAUDE.md` / security docs, and the
built-in checklist. Where the repo's rules are stricter, they win.

## Server code
- A new or changed route needs authentication and an authorization check, the way the repo's other routes do it. A route without them is a finding.
- No string-built SQL: use the repo's query builder or ORM, or a raw query with bound parameters only (`$1`, `:name`). Never interpolate user input into SQL, shell commands or file paths.
- A write that touches more than one table runs in one transaction; side effects outside the database (events, messages, exports) run only after commit.
- Validate every request at the edge. Don't trust IDs from the client without checking that the caller may access that entity.
- Never log tokens, secrets, credentials or full request bodies.
- Schema changes need a migration. A migration must not drop or rewrite data without an explicit plan step saying so.

## Browser code
- No `v-html`, `innerHTML` or `dangerouslySetInnerHTML` with data from the API or the user.
- Don't store tokens in `localStorage`, and don't put them in URLs.
- Route guards must not be weakened or bypassed.

## Everywhere
- No secrets, keys, tokens or real personal data in code, tests, fixtures or logs. Use env/config.
- No new network hosts, CI workflow changes (`.github/`) or dependency additions unless the plan names them.
