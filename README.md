# Slipway

**You decide. The agents do the chores.**

Slipway takes a ticket from **Jira** or **GitHub Issues** to a reviewed, merged pull request. AI agents read the ticket, plan, code test-first, review their own diff, open the PRs, fix CI and answer review threads. **You** approve the intent and the plan, **a teammate** reviews the PR, and **you** ship.

It works on any repos you list, runs on **Claude Code** (Anthropic directly, or through your own gateway) or on **Cursor** with your Cursor credits, and comes with **slipway-ui**, a local console in your browser.

> **macOS only.** Start with a small bug.

## How a ticket flows

```mermaid
flowchart TB
  subgraph S1["① Understand"]
    direction LR
    A([Ticket]) --> B[Intake] --> C[Intent + spec] --> G1{{you approve}}
  end
  subgraph S2["② Build"]
    direction LR
    D[Plan] --> G2{{you approve}} --> E[Code, test-first] --> F[Self-review]
    F -. findings .-> E
  end
  subgraph S3["③ Ship"]
    direction LR
    P[One PR per target branch] --> G3{{teammate reviews}} --> M[Merge] --> R([you ship])
  end
  S1 --> S2 --> S3

  classDef human fill:#ccfbf1,stroke:#0f766e,color:#000
  classDef agent fill:#e2e8f0,stroke:#475569,color:#000
  class G1,G2,G3,R human
  class A,B,C,D,E,F,P,M agent
```

Teal is people, grey is agents. You never create a branch, write a commit message, open a PR or copy a link into the tracker, and you never lose a decision.

## What you get

- **Your time goes to decisions, not plumbing.** Branches, PRs, CI fixes and thread replies are done for you, always to the repo's own conventions.
- **A checked diff before anyone reviews it.** Up to four read-only passes compare the code with the approved plan, the repo's rules and security.
- **Plans that live with the code.** The approved plan is committed in `intents/<KEY>/`, so reviewers check the code against what was agreed.
- **One place for everything.** slipway-ui: what needs you, every agent live, documents to review and approve (with comments and screenshots), a real terminal, and your Claude Code and Cursor chats, ready to continue.
- **Claude or Cursor**, per ticket if you like. Each runtime maps three tiers (reason, code, fast) to its own models.
- **Safe by design.** A guard checks every agent action, on both runtimes: no force-push, no push to a target branch, no merge without the checks you require, no writes outside the ticket's worktree and its own `~/.slipway/<KEY>/` folder.
- **Your setup, not ours.** Any number of repos, each with a small profile of its own check commands; any list of target branches (the last one is merged); Jira or GitHub Issues.

## Try it

```
git clone https://github.com/ahmedebaid393/slipway.git
cd slipway
./install.sh
```

The installer asks for your repos, your tracker, your target branches and (optionally) an Anthropic gateway, and writes them to `~/.claude/slipway.json`. Then restart Claude Code, open **Slipway** (Spotlight, or `~/Applications/Slipway.app`), and press **New ticket**. Or type `/slipway PROJ-1234` in Claude Code.

To remove it: `./install.sh --uninstall` (keeps your tickets in `~/.slipway`; add `--purge` to delete them too).

## Configuration

`~/.claude/slipway.json`, written by `install.sh` and yours to edit:

```json
{
  "ghUser": "you",
  "repos": [{ "name": "api", "path": "~/code/api", "profile": "~/code/slipway-profiles/api.sh" }],
  "worktrees": "~/code/slipway-wt",
  "tracker": { "type": "jira", "jira": { "site": "acme.atlassian.net", "project": "ABC", "subtaskTemplate": null } },
  "branches": { "targets": ["main"] },
  "merge": { "requireApproval": true },
  "gateway": { "anthropicBaseUrl": null, "keychainService": "ANTHROPIC_API_KEY", "extraAllowedHosts": [] },
  "gates": "ui"
}
```

- **repos:** each repo's name (used for its worktrees and in the UI), its checkout, and a **profile**: a bash file with its check commands. Copy [`skills/slipway/profiles/example-node.sh`](skills/slipway/profiles/example-node.sh) and adapt it to the repo's CI.
- **tracker:** `jira` (through the Atlassian MCP server; keys like `ABC-12`) or `github` (`"github": { "repo": "you/app" }`; keys like `GH-12`). The ticket is read-only for Slipway in both cases.
- **branches.targets:** one PR per target branch; the last one is the one Slipway merges (the others are yours).
- **merge.requireApproval:** `false` lets a solo maintainer merge without a second approver (green checks and zero open threads are still required).
- **gateway:** leave it out to talk to Anthropic directly. With `anthropicBaseUrl` set, the installer adds the base URL and a Keychain-backed key helper to Claude Code's settings.

## Read more

| If you want to… | Read |
|---|---|
| onboard: a first hour, step by step, on a made-up ticket | [docs/onboarding.md](docs/onboarding.md) |
| install it and run your first ticket | [docs/getting-started.md](docs/getting-started.md) |
| know every stage and command | [skills/slipway/README.md](skills/slipway/README.md) |
| use slipway-ui, the console | [dashboard/README.md](dashboard/README.md) |
| know what it will never do, and how that's enforced | [hooks/README.md](hooks/README.md) |
| review a PR it opened | [docs/for-reviewers.md](docs/for-reviewers.md) |
| change it | [CONTRIBUTING.md](CONTRIBUTING.md) |

## License

[MIT](LICENSE)
