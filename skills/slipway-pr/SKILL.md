---
name: slipway-pr
description: Pull request delivery stage for /slipway. Pushes fix|feat/<KEY>, opens or updates cross-linked PRs for every target branch, posts/updates the single review report comment, and updates Jira sub-tasks if configured. Never approves or merges.
argument-hint: "PROJ-1234 [repo]"
model: haiku
allowed-tools: Read, Write, Edit, Bash(slipway *), Bash(git -C *), Bash(gh pr list *), Bash(gh pr create *), Bash(gh pr edit *), Bash(gh pr view *), Bash(gh pr comment *), Bash(gh api *), Bash(gh repo view *), Bash(jq *), mcp__atlassian__getJiraIssue, mcp__atlassian__addCommentToJiraIssue, mcp__atlassian__addOrEditJiraIssueComment, mcp__atlassian__transitionJiraIssue, mcp__atlassian__getTransitionsForJiraIssue, mcp__atlassian__discover, mcp__atlassian__executeRead
---

# `slipway-pr` — Push, Open Cross-Linked PRs & Publish Review Report

Arguments: `$ARGUMENTS`. Read `~/.slipway/<MAIN>/state.json` and run `slipway config` to obtain tracker settings and target branches (`branches.targets`; the final branch is the merge target).

## Preconditions (per repo — abort if any fails)
- `~/.slipway/<MAIN>/review-<repo>.md` exists with zero open **blocking** findings.
- Most recent full `slipway verify` summary contains zero `FAIL` entries.
- Active worktree branch matches `state.work[repo].branch` and `^(fix|feat)/<project>-\d+$`.
- `git -C <wt> status --porcelain` is clean (ignoring gitignored files).
- `<wt>/intents/<MAIN>/plan.md` is committed on the branch.

## Delivery Steps (per repo)
1. **Push branch:** Run `git -C <wt> push -u origin <branch>` directly without piping. Use a blocking `Bash` call with a generous timeout (e.g. `600000`) to accommodate pre-push hooks; never use `run_in_background`. If a hook fails, record `state.blocked` and stop.
2. **Compose PR title:** `<kind>(<commit scope>): <lowercase summary>`. Use comma-separated Jira sub-task key(s) for `<commit scope>` (or `<MAIN>` for GitHub Issues), and the sub-task summary without repo prefix (or issue title). Because PRs are squash-merged, this becomes the changelog commit line.
3. **Render PR body:** Populate `~/.claude/skills/slipway/templates/pr-body.md` and save to `~/.slipway/<MAIN>/pr-body-<repo>.md`:
   - `{{USER}}`: `ghUser` from `~/.claude/slipway.json`;
   - `{{TICKET_LINK}}`: Jira `[<MAIN>](https://<jira site>/browse/<MAIN>)` or GitHub Issues `Refs <owner>/<repo>#<n>` (`Refs #<n>` when in the same repo; never `Closes` or `Fixes`);
   - `{{SUBTASK_LINKS}}`: Jira ` · sub-task(s): ` plus links per sub-task; empty for GitHub Issues;
   - `{{PLAN_URL}}`: `https://github.com/<owner>/<repo>/blob/<branch>/intents/<MAIN>/plan.md` (owner/name from `gh repo view --json owner,name`);
   - `{{SPEC_LINK}}`: ` · [spec](…/spec.md)` for features, empty otherwise;
   - `{{WHAT_WHY}}` and `{{ACS}}`: sourced from `refined.md`;
   - `{{TIER}}` and `{{TIER_HINT}}` from `review-<repo>.md`:
     - `Reviewed`: `"full read of the diff required"`;
     - `Attested`: `"read the report, inspect the diff as needed"`;
     - `Automated`: `"docs/tests only"`.
4. **Create or update one PR per target branch (idempotent):** For each `base` in `branches.targets`:
   - Query `gh pr list --head <branch> --base <base> --state open --json number --jq '.[0].number'`.
   - If present, update via `gh pr edit <n> --title … --body-file …`; otherwise create via `gh pr create --base <base> --head <branch> --title … --body-file …`.
   - Record `<n>` under `state.work[repo].prs[base]`.
5. **Cross-link multi-target PRs:** When multiple target branches exist, populate `{{RELATED_PRS}}` as 2-space indented nested bullets (e.g. `  - development: #12` / `  - main: #13`) and update every PR via `gh pr edit`. For single-target repos, set `{{RELATED_PRS}}` to `  - none`.
6. **Publish or update in-place review report comment:** For each PR:
   - Locate existing report comment via `gh api repos/<owner>/<repo>/issues/<n>/comments --jq '[.[] | select(.body | startswith("<!-- slipway-review-report -->"))][0].id'`.
   - If found, patch it in place: `gh api -X PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@<review-<repo>.md>`.
   - Otherwise post a new comment: `gh pr comment <n> --body-file <review-<repo>.md>`.
7. **Jira sub-task update (Jira only, best effort):** For each sub-task of this repo:
   - Post or update a single comment listing PR links, risk tier, and plan link (edit any prior Slipway comment rather than adding duplicates).
   - Transition the sub-task to *In Review* if available (never transition to Done).
   Skip completely for GitHub Issues.
8. **Update state:** Run `slipway state set <MAIN> '.stage = "in-review"'` (including updated `.work.<repo>.prs`) and `slipway state log <MAIN> pr "PRs <numbers>"`.

## Strictly Prohibited
- `gh pr merge` (merging is restricted to `slipway-merge`), `gh pr review --approve`, force-pushing, or pushing unrelated branches.
- Any write to the primary business ticket or its parent/epic (GitHub Issues remain strictly read-only).

Report the PR links and risk tier per repository. Unless `state.watch.cron` is already active, remind the user to request teammate review, optionally start `/slipway <MAIN> watch` (or run `/slipway <MAIN> fix-review` manually), and run `/slipway <MAIN> merge` once ready.
