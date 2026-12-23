---
name: spec
description: Feature specification skill (/spec). Expands refined.md into spec.md with per-AC behavior, edge cases, interfaces, non-functional requirements, and owner sign-off flags. Invoked by /intent prior to Gate 1.
argument-hint: "PROJ-1234"
model: opus
allowed-tools: Read, Grep, Glob, Write, Edit, AskUserQuestion
---

# `/spec` — Behavioral Specification (Features Only)

Primary ticket: `$ARGUMENTS`.
- Read `~/.slipway/<KEY>/refined.md`, `context.md`, and relevant repository guidelines (root `AGENTS.md` / `CLAUDE.md` plus guidelines inside hotspot directories).
- If `state.type` is not `feature`, respond `"no spec for fix intents"` and exit.

Write `~/.slipway/<KEY>/spec.md` beginning with:
`<!-- generated-by: /spec · slipway · <model> · <UTC> -->`

Structure the specification into six concise sections:
1. **Behaviour per AC:** Given / When / Then behavior for every acceptance criterion, explicitly covering error paths and empty states.
2. **Edge cases:** Pre-existing data compatibility, versioning/history semantics (append vs. in-place update), permission boundaries, concurrent modifications, and external system sync ownership.
3. **Interfaces:**
   - API endpoints and request/response payload changes (covering every API surface exposing the same underlying data);
   - affected UI screens and views;
   - published events, webhooks, or queue messages.
4. **Non-functional requirements:** Query performance (pagination, N+1 prevention), structured logging per repository standards, schema migrations, and backfill considerations.
5. **Concerns for owners:** Flag **security** (authn/authz, input validation), **data protection** (PII handling), and **accessibility** (UI surfaces) individually as `OK` or `needs owner: <person/team>`.
6. **Out of scope:** Carry forward from `refined.md` and refine with any boundaries uncovered during specification.

## Authoring Standards
- Use `AskUserQuestion` (at most 4 questions) only for genuine behavioral gaps. Follow `/intent` clarity rules: zero unexplained jargon and verify actual code routes before asking (for instance, a ticket mentioning `"PATCH"` may map to an existing `POST /items/:id/versions` endpoint with checks already enforced).
- Never leave placeholder or half-specified edge cases in `spec.md`; resolve ambiguities with the user and write the concrete decision.
- Keep the entire document crisp enough for a 3-minute engineering review.
- Return control to `/intent` to present Gate 1.
