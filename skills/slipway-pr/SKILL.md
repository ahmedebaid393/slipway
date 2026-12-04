---
name: slipway-pr
description: Stage 7 of /slipway. Pushes fix|feat/<KEY> and opens (or updates) one PR from that branch per target branch (branches.targets), with the AI stamp and links to the in-repo plan; posts or updates the review report as one PR comment; with Jira, links them on the sub-task. Never approves or merges.
argument-hint: "PROJ-1234 [repo]"
model: haiku
allowed-tools: Read, Write, Edit, Bash(~/.claude/skills/slipway/scripts/*), Bash(git -C *), Bash(gh pr list *), Bash(gh pr create *), Bash(gh pr edit *), Bash(gh pr view *), Bash(gh pr comment *), Bash(gh api *), Bash(gh repo view *), Bash(jq *), mcp__atlassian__getJiraIssue, mcp__atlassian__addCommentToJiraIssue, mcp__atlassian__addOrEditJiraIssueComment, mcp__atlassian__transitionJiraIssue, mcp__atlassian__getTransitionsForJiraIssue, mcp__atlassian__discover, mcp__atlassian__executeRead
---

# slipway-pr: push, open the PRs, post the report

Arguments: `$ARGUMENTS`. Read `state.json`. `~/.claude/skills/slipway/scripts/slipway-config.sh` prints the tracker and
the target branches (the last one is the merge target). For each repo in `state.repos`:

## Preconditions (stop if any fails)
- `review-<repo>.md` exists, and its findings contain no open **blocking** item.
- The last full `slipway-verify` has no `FAIL`.
- The worktree branch equals `state.work[repo].branch` and matches `^(fix|feat)/<project>-\d+$`.
- `git -C <wt> status --porcelain` is empty, apart from ignored files.
- `<wt>/intents/<MAIN>/plan.md` is committed.

## Steps
1. **Push.** Run `git -C <wt> push -u origin <branch>` as a plain command, never piped.
   - A pre-push hook may run a long suite: use a blocking Bash call with a long `timeout` (for example 600000) and wait for it. Never `run_in_background`.
   - If the hook fails: set `state.blocked` and stop.
2. **Title:** `<kind>(<commit scope>): <summary, lower-case start>`. The commit scope is the sub-task key(s) of this repo, comma-separated, with Jira, or `<MAIN>` with GitHub Issues; the summary is the sub-task's summary without its repo prefix, or the issue title. PRs are squash-merged, so this becomes the commit.
3. **Body.** Fill `~/.claude/skills/slipway/templates/pr-body.md`:
   - `{{USER}}` = your GitHub login (`ghUser` in `~/.claude/slipway.json`)
   - `{{TICKET_LINK}}` = Jira: `[<MAIN>](https://<jira site>/browse/<MAIN>)`; GitHub Issues: `Refs <owner>/<repo>#<n>` (or `Refs #<n>` when the issues live in this repo). Never `Closes` or `Fixes`: the issue is the business ticket and stays open for its owner.
   - `{{SUBTASK_LINKS}}` = Jira: ` · sub-task(s): ` and a link per sub-task; GitHub Issues: empty
   - `{{PLAN_URL}}` = `https://github.com/<owner>/<repo>/blob/<branch>/intents/<MAIN>/plan.md`; get the owner and repo from `gh repo view --json owner,name`
   - `{{SPEC_LINK}}` = ` · [spec](…/spec.md)` for features, empty otherwise
   - `{{WHAT_WHY}}` and `{{ACS}}` come from `refined.md`
   - `{{TIER}}` and `{{TIER_HINT}}` come from the report:
     - *Reviewed*: "full read of the diff required";
     - *Attested*: "read the report, open the diff where you want";
     - *Automated*: "docs/tests only".
   - Write the result to `~/.slipway/<MAIN>/pr-body-<repo>.md`.
4. **One PR per target, idempotent.** For each `base` in the target branches, in order:
   - Run `gh pr list --head <branch> --base <base> --state open --json number --jq '.[0].number'`.
   - If it exists: `gh pr edit <n> --title … --body-file …`. Otherwise: `gh pr create --base <base> --head <branch> --title … --body-file …`.
   - Save the number to `state.work[repo].prs[base]`.
5. **Cross-link** (only with more than one target). Fill `{{RELATED_PRS}}` as nested sub-bullets (2-space indent, one per target branch), for example:
   ```markdown
     - development: #a
     - main: #b
   ```
   Then `gh pr edit` every PR with the final body. With one target, `{{RELATED_PRS}}` is `  - none`.
6. **Review report: one comment per PR, edited in place.** For each PR:
   - Find our comment: `gh api repos/<owner>/<repo>/issues/<n>/comments --jq '[.[] | select(.body | startswith("<!-- slipway-review-report -->"))][0].id'`.
   - If found: `gh api -X PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@<review-<repo>.md>`.
   - Otherwise: `gh pr comment <n> --body-file <review-<repo>.md>`.
7. **Jira (best effort, Jira only).** For each sub-task of this repo:
   - Add one markdown comment listing the PR links, the risk tier and the plan link. Edit the previous slipway comment instead of adding a new one, if there is one.
   - Move the sub-task to *In Review* if the workflow has it (find the transition id first). Never move anything to Done.
   With GitHub Issues there is nothing to do here: the issue is never written to.
8. `slipway-state.sh set <MAIN> '.stage = "in-review"'` (and the PR numbers in `.work.<repo>.prs`), then `slipway-state.sh log <MAIN> pr "PRs <numbers>"`.

## Never
`gh pr merge` (merging is only `slipway-merge`, the merge-target PR only), `gh pr review --approve`, force-push, or pushing any other branch.
Any write to the main (business) ticket or its parent: with Jira, comments, links and status go only on the sub-task(s); with GitHub Issues, nothing at all (`gh issue` is read-only, the guard enforces it).

Tell the user:
- the PR links per repo, and the tier;
- "ask a teammate to review; run `/slipway <MAIN> watch` so failing checks, conflicts with the merge target and new threads are handled while you wait (or `/slipway <MAIN> fix-review` by hand); once the PR to the merge target is ready, run `/slipway <MAIN> merge`".
- If `state.watch.cron` is already set (this push came from a watch), skip that hint.
