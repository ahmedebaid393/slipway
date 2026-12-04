# Onboarding: your first hour with Slipway

[← back to the README](../README.md)

A checklist to follow alone or with a teammate who already uses Slipway. You practise everything in slipway-ui, the browser console, on a made-up ticket first: nothing there can reach git, GitHub or the tracker. Then you take one small real bug.

## Before you start (about 15 min)
- [ ] You are on **macOS**.
- [ ] `gh auth status` shows you logged in.
- [ ] Claude Code works with Anthropic models (directly or through your gateway), or the Cursor CLI is installed and `agent login` is done.
- [ ] Your repos are cloned, and you know the commands their CI runs (lint, test, build): they go into each repo's profile.
- [ ] You've read **How a ticket flows** in the [README](../README.md): two gates are yours (intent, plan), one is a teammate's (the PR review).

## 1. Install (about 10 min)
- [ ] `git clone https://github.com/ahmedebaid393/slipway.git && cd slipway && ./install.sh`, and answer its questions (repos, tracker, target branches).
- [ ] For each repo, copy `skills/slipway/profiles/example-node.sh`, adapt it, and set `repos[].profile`.
- [ ] Do every line it prints as `MISSING` or `NOT logged in`.
- [ ] Add `"gates": "ui"` to `~/.claude/slipway.json`, so you review and approve in slipway-ui.
- [ ] Run `./install.sh` again: it should end with `failed=0` (the guard's tests) and `Nothing changed`.
- [ ] Open **Slipway** (Spotlight or `~/Applications/Slipway.app`). Without the service, run `slipway-dashboard` and open the link it prints. The `?t=…` in it enables the buttons; without it the page is view-only.

## 2. The tour, on a made-up ticket (about 25 min)
`dashboard/test/make-sandbox.sh 1` builds `SBX-1`, a fictional story waiting at gate 1. The guard keeps it inside `~/.slipway/SBX-1/`, and it ends after gate 2.
- [ ] **Find your way.** slipway-ui opens on its welcome page. Your tickets are in the sidebar, newest first; made-up tickets sit in their own **Sandbox** group. A ticket opens on **Now**: the one thing to do, with its button.
- [ ] **Gate 1.** Open `SBX-1` and its **Review** tab. Comment on one acceptance criterion (hover it and press the bubble, or click it and press `c`), then **Request changes**. Watch the agent revise and answer, compare the versions, then **Approve**.
- [ ] **Watch it work.** **Now** shows the running agent live; **Agents** lists every agent; **Activity** is the workflow and guard log.
- [ ] **Gate 2.** Review the plan and **Approve**. The sandbox stops there.
- [ ] **Claude or Cursor.** Reset with `make-sandbox.sh 1`, open **More → Runtime and models…**, switch **Runs on**, and run the gates again.
- [ ] **Stop and resume.** **More → Stop ticket**, then **Resume**.
- [ ] Clean up: `dashboard/test/make-sandbox.sh 1 --remove`.

## 3. Your first real ticket
- [ ] Pick a **small bug** with clear acceptance criteria. Your main checkout must not be on `fix/<KEY>`.
- [ ] **New ticket** in slipway-ui (it lists your open tickets), pick it, **Start**.
- [ ] Gates 1 and 2 as in the tour. The first worktree runs the profile's `setup()`, which can take a few minutes.
- [ ] Read the PR(s) and the review report comment, then ask a teammate to review.
- [ ] Optional: **Watch the PRs**.
- [ ] Once it's ready: **Merge**. Shipping and setting Done stay yours.

## Good to know
- **"The guard denied it" means it worked.** The agent stops and says what it wanted to do.
- **Permission cards are normal.** **Allow once**, **Always allow** or **Deny** on the ticket's **Now** tab.
- **One owner per ticket.** A terminal `/slipway` session and slipway-ui never work on the same ticket at once; **Take over** frees it.
- **Limits.** 3 fix rounds per kind, then the ticket stops; **Allow one more round & continue** is the only way past.
- **Emergency brake.** `touch ~/.slipway/STOP` stops every agent on the machine; `rm ~/.slipway/STOP` resumes.

## Read next
- [getting-started.md](getting-started.md): everything `install.sh` changes, and Cursor in detail.
- [dashboard/README.md](../dashboard/README.md): every part of slipway-ui.
- [hooks/README.md](../hooks/README.md): what it will never do, and how that's enforced.
- [for-reviewers.md](for-reviewers.md): for the teammate who reviews your PRs.
