# Reviewer Playbook

[← Home](../README.md)

> **TL;DR:** Slipway agents plan, implement, and self-review pull requests only after the author approves the intent and plan. **Your human review is still the required merge gate.**

---

## Anatomy of a Slipway Pull Request

- **Branch & Target Strategy (`fix|feat/<KEY>`):** Multi-target repositories receive one cross-linked PR per target branch from a single ticket branch. Only the final target branch PR is eligible for Slipway's squash-merge step.
- **Scoped Commits & Conventional Title:** Commits correspond 1:1 with approved plan steps; the PR title (`fix(<KEY>): …`) becomes the squash-merge commit message.
- **Committed Plan (`intents/<KEY>/`):** Stores the approved `plan.md`, `metadata.yml`, and (for features) `spec.md`, stamped with `generated-by`. Check code directly against this agreed scope.
- **Live `Review report` Comment:** Updated in place with read-only self-review outcomes, risk tier, acceptance-criteria test coverage, verdict, and an explicit **Not checked** list.
- **Automated Replies (`slipway:` prefix):** Thread replies posted under the author's GitHub login stating either `fixed in <sha> — …` or `not changed — <reason>`.
- **Read-Only Ticket Links:** Uses `Refs #<n>` (GitHub Issues) or a linked technical sub-task (Jira). Agents never mutate or close the primary business ticket.

## Risk Tiers

| Tier | Meaning | Reviewer Focus |
|---|---|---|
| `Automated` | Low-risk scoped change covered by automated checks | Confirm intent match and **Not checked** items |
| `Attested` | Moderate impact requiring closer verification | Inspect test assertions and edge cases |
| `Reviewed` | High-risk surface (security, auth, migrations, infra, guards) | Full line-by-line review mandatory |

## Reviewing Effectively

**Do**
- Start with the **Not checked** section of the review report and any `Reviewed`-tier files.
- Leave review comments directly on the PR when changes are needed.
- Resolve conversation threads yourself once satisfied with the fix or explanation (agents cannot resolve threads).
- Approve when ready to merge.

**Don't**
- Push commits directly onto the PR branch—Slipway never force-pushes or rebases, so external commits can block the agent's next push.

## Merge Preconditions

Slipway allows squash-merging only when **all** of the following hold:
1. All required status checks are green.
2. The PR branch merges cleanly with no conflicts.
3. Zero review threads remain unresolved.
4. An independent teammate approval is present (unless the repository sets `merge.requireApproval: false`).
