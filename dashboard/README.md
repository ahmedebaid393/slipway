# slipway-ui: your console

[← back to the README](../README.md)

```
slipway-dashboard
```

Open the link it prints (`http://127.0.0.1:4370/?t=…`) once; it keeps working across restarts. Without the link the page is view-only, which is handy for showing a ticket to someone.

## No terminal needed (macOS)

`./install.sh` sets up a launchd LaunchAgent that keeps slipway-ui running from login on, and `~/Applications/Slipway.app`. Open **Slipway** from Spotlight or the Dock: it opens the unlocked link in your browser (starting the service first if needed).

```
slipway-dashboard service install [--dev|--stable] [--port N]   # stable is the default; re-install keeps your choice
slipway-dashboard service status | restart | stop | uninstall
slipway-dashboard open                                          # what Slipway.app runs
```

- **stable** runs the code as it is; after you change it, `slipway-dashboard service restart`.
- **dev** restarts by itself on every change in this repo.
- Log: `~/.slipway/logs/dashboard.log`. Only one slipway-ui can own the port.

## What you can do
- **Start from the welcome page:** how a ticket flows, a first-hour checklist, a tour of the screens and links to these guides.
- **See what needs you.** The sidebar lists your tickets newest first, with a number when one waits for you and a label for its kind and stage; filter by status. Made-up sandbox tickets sit in their own group. A ticket opens on **Now**: a gate to review, a question from an agent, open review threads, a failing check or a PR ready to merge, each with the button that handles it, and what the running agent is doing, live.
- **Review like a document, not a chat.** Intent, spec and plan rendered, with every version (changes highlighted). Comment on any paragraph, with screenshots (paste, drop or **Add image**). **Request changes**, and the agent revises and answers each comment; **Approve**, and the workflow continues by itself. Your approval is bound to the exact versions you read.
- **Run everything from one page.** **New ticket** (with a picker of your open tickets), **Continue**, **Stop ticket**, **Resume**, **Fix review threads**, **Watch the PRs** and **Merge**. Agent questions appear as cards you answer right there.
- **Watch the agents think.** What each one is doing, its checklist, its result, every command and diff behind it.
- **Know what it costs.** Spend per ticket and per agent; at in-review each ticket gets **How it went**, and the welcome page a **Track record**.
- **One owner per ticket.** If a terminal session holds the ticket, a banner says so and **Take over** frees it, after asking.
- **Be told, not checking.** A Mac notification when something new needs you, even with the page closed (`--no-notify` turns them off).
- **A terminal, right here.** Up to 6 real shells in a dock at the bottom of every page; they keep running across page changes and reloads.
- **Your chats in one place.** **Chats** lists your Claude Code and Cursor chats, grouped and searchable. **Continue in a terminal** resumes a Claude chat; Cursor chats get **Open in Cursor**.
- **Light and dark**, following your system until you pick one.

## Which chats are listed
- Only agents on the repo's allowlist, `settings/agents.json` (Claude Code, Cursor), and only the ones you chose at install (`./install.sh --chats` asks again).
- **Nothing is copied.** slipway-ui reads each agent's own files; Cursor's database is opened read-only. A summary list is kept in `~/.slipway/chats-index.json` (mode 600), never the conversation. Messages are read live when you open a chat.

## Try it on a made-up ticket
`dashboard/test/make-sandbox.sh` builds `SBX-1`, a fictional story waiting at gate 1. Sandbox tickets run the gates and the plan for real, but the guard keeps them inside `~/.slipway/SBX-<n>/`: no git, GitHub, tracker or worktrees. `make-sandbox.sh 1 --remove` deletes one.

## How it's built and secured
- **Local only:** listens on `127.0.0.1`, rejects foreign `Host` headers, reads only local files plus `git` and `gh` for PR state.
- **Every action** needs the launch link's token (an HttpOnly, SameSite=Strict cookie), the page's own origin and a custom header. The token is kept in `~/.slipway/.ui-token` (mode 600); `slipway-dashboard --new-link` replaces it.
- **Strict CSP:** scripts from slipway-ui only; styles only with a per-request nonce, which the page passes to PrimeVue and xterm.
- **Agents can't press the buttons:** the guard denies them slipway-ui's actions, its token, and the approvals, review comments and attached images.
- **Images** are checked by their own bytes (PNG, JPEG, WebP or GIF; never SVG), at most 5 MB and 6 per comment.
- **A run** is exactly `/slipway <KEY>`, started through the Claude Agent SDK (or the Cursor CLI), with your settings, skills and the guard. One run per ticket, at most two at a time, capped at 200 turns and 15 USD (Cursor: 60 minutes); change them under `limits` in `~/.claude/slipway.json`.
- **The PR watch** runs inside slipway-ui every ~10 minutes and starts an agent only when something changed.
- **"My tickets"**: with GitHub Issues, a plain `gh issue list --assignee @me`; with Jira, one read-only search through your Atlassian MCP (that run has no other tool, and slipway-ui fixes its query).

## The page
- Vue 3 + TypeScript, Pinia stores (`ui/src/stores/`), PrimeVue 4 (MIT) on its Aura theme with a teal preset (`ui/src/theme.ts`), Tailwind 4 with `tailwindcss-primeui`, and Phosphor icons. Built by Vite into `dist/`, which `server.mjs` serves.
- `npm run build` type-checks (`vue-tsc`) and builds; `npm run typecheck` only checks.
- Every dependency is pinned in `package-lock.json` and resolves from the public npm registry.

## Working on slipway-ui
- `server.mjs` (HTTP and actions), `config.mjs` (`~/.claude/slipway.json`), `terminal.mjs` (shells), `chats/` (one reader per agent), `collect.mjs` (tickets and transcripts), `attention.mjs` (what needs you), `conductor.mjs` (runs), `docs.mjs` (review documents, comments, gates), `watcher.mjs` (PR watch), `jira.mjs` (My tickets), `ui/` (the page).
- `lock.mjs` and `state.mjs` (the run lock and atomic state writes, the same rules as `slipway-lock.sh` and `slipway-state.sh`), `keys.mjs` (ticket-key rules from `tracker`).
- Tests: `node --test dashboard/*.test.mjs`. They start their own slipway-ui with a temporary HOME and fake runs, so they never touch `~/.slipway` or start an agent.
