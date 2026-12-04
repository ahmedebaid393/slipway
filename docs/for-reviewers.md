# For reviewers: what you'll see on these PRs

[← back to the README](../README.md)

A Slipway PR was planned, written and self-reviewed by agents, after a developer approved the intent and the plan. **Your review is still the one that counts.**

| You'll see | What it is |
|---|---|
| **One PR per target branch** from one branch `fix\|feat/<KEY>`, linked to each other when there is more than one | The same code. Only the PR to the merge target (the last target branch) is merged by the workflow. |
| **PR title and commits scoped to the ticket** (`fix(<KEY>): …`, one commit per plan step) | The squash commit becomes the changelog line. |
| **An `intents/<KEY>/` folder**: `plan.md`, `metadata.yml` (and `spec.md` for features), stamped `generated-by` | The approved plan. Check that the code does what was planned, and nothing more. |
| **One "review report" comment**, edited in place | The agent's own review: risk tier, verdict, passes run, and what wasn't checked. A starting point, not a substitute for yours. |
| **Replies starting with `🤖 slipway:`** on your threads | `fixed in <sha>`, or `not addressed — <reason>`. |
| **A link to the ticket** (`Refs #<n>` for GitHub Issues; a Jira sub-task with Jira) | The ticket is never changed by the agents; with Jira, their notes go on a sub-task. |

## Please
- Review as usual.
- Comment rather than push to the branch. The agent never force-pushes, so its next push would fail.
- Resolve threads yourself when you're satisfied; the agent never resolves them.
- Approve when you're happy. The workflow merges only with green checks, no open threads and, unless the developer turned it off, an approval from someone other than them.
