---
name: spec
description: /spec skill (Feature intents only). Turns the drafted intent (refined.md) into spec.md, covering acceptance criteria detail, edge cases, out of scope, and non-functional, security and data-protection concerns flagged for their owners. Called by /intent before gate 1.
argument-hint: "PROJ-1234"
model: opus
allowed-tools: Read, Grep, Glob, Write, Edit, AskUserQuestion
---

# /spec: what exactly must be true (Feature only)

Main ticket: `$ARGUMENTS`.
- Read `refined.md`, `context.md`, and the repo's own rules (root `AGENTS.md` / `CLAUDE.md` and the ones of the hotspots' folders).
- If `state.type` is not `feature`, say "no spec for fix intents" and stop.

Write `~/.slipway/<KEY>/spec.md` with the first line `<!-- generated-by: /spec · slipway · <model> · <UTC> -->`. It has these sections:
1. **Behaviour per AC:** for each AC, the given / when / then, including error and empty states.
2. **Edge cases:** data that already exists, versioning or history (new record vs in place), permissions, concurrency, data owned or synced by another system.
3. **Interfaces:**
   - API endpoints and request/response changes (every API over the same data, if there is more than one);
   - screens touched;
   - events or messages published.
4. **Non-functional:** performance (lists, N+1), logging (the repo's conventions), migrations and existing data.
5. **Concerns for owners:** security (authorization, input validation), data protection (personal data), accessibility (screens). Mark each one `OK` / `needs owner: <who>`.
6. **Out of scope:** copy it from `refined.md` and extend it if needed.

- Ask the user (AskUserQuestion, ≤ 4 questions) only about real gaps. The `/intent` question rules apply: no unexplained jargon, and check the code first. For example, a ticket's "PATCH the item" can turn out to be a `POST item/:id/versions` route, with the check it asks for already in place.
- Don't leave a half-written edge case in the file. Ask the question, then write the answer in.
- Keep it short. A reviewer must be able to read it in 3 minutes.
- Return to `/intent`, which runs gate 1.
