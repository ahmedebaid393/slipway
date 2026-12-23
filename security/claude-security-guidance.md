# Slipway Security Guidance

Audit every code edit and commit against these baseline security rules alongside the target repository's own `AGENTS.md`, `CLAUDE.md`, and security documentation. Whenever a repository enforces stricter rules, the repository's rules take precedence.

## Backend & Service Code
- **Authentication & authorization parity:** Every new or modified route, endpoint, or resolver must enforce authentication and authorization consistently with sibling endpoints. Missing auth checks are blocking defects.
- **Injection prevention:** Never build SQL queries via string concatenation or interpolation; use the repository's ORM, query builder, or bound parameterized queries (`$1`, `:name`, `?`). Never interpolate untrusted input into shell commands or filesystem paths.
- **Transactional integrity:** Multi-table mutations must execute within a single database transaction, with external side effects (webhooks, queues, emails, exports) dispatched only after commit succeeds.
- **Edge validation & access control:** Validate all inbound payloads at the service boundary. Never trust client-supplied identifiers without verifying the caller's ownership or permission to access the target resource.
- **Safe logging:** Never emit API keys, session tokens, passwords, credentials, or raw request payloads containing sensitive data into logs.
- **Safe migrations:** Schema modifications require explicit migration scripts. Never drop tables/columns or destructively rewrite existing data unless explicitly specified in the approved plan.

## Frontend & Client Code
- **XSS prevention:** Never pass API responses or user-supplied text into `v-html`, `innerHTML`, or `dangerouslySetInnerHTML`.
- **Token hygiene:** Never persist authentication tokens in `localStorage` or expose secrets in query strings or URLs.
- **Navigation guards:** Never disable, weaken, or bypass client-side authentication or authorization route guards.

## Global Rules
- **Zero embedded secrets or PII:** Never commit real credentials, tokens, private keys, or personal data into source code, tests, fixtures, or logs; source secrets from environment variables or secure keychains.
- **Boundary changes require plan approval:** Do not introduce new outbound network hosts, modify CI/CD workflows (`.github/`), or add third-party dependencies unless explicitly named in the human-approved plan.
