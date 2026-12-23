#!/usr/bin/env -S python3 -I
"""PreToolUse guard for all Claude Code and Cursor sessions (registered in ~/.claude/settings.json, which Cursor
also loads, and in ~/.cursor/hooks.json with failClosed).

Deterministic safety net under the /slipway skills: a prompt can be ignored, this cannot.
- DENY  = never allowed, for any agent.
- ASK   = needs a human click (used outside /slipway worktrees, where you may legitimately want it).
- Inside /slipway worktrees (WT_ROOT) the ASK cases become DENY. In Cursor they always do: Cursor accepts "ask"
  from preToolUse but doesn't enforce it.
Cursor sends its own tool names (Shell, StrReplace, ...) and an empty cwd; from_cursor() maps them to Claude's.
Kill switch: while ~/.slipway/STOP exists, every tool call is denied (the emergency brake, terminal only).
Per-ticket stop: while ~/.slipway/<KEY>/STOP exists, calls for that ticket are denied: from its worktree, or from a
session Slipway registered for it in ~/.slipway/<KEY>/sessions.json. Other tickets and sessions carry on.
Human-only files: gate approvals and review comments that Slipway writes for the user
(~/.slipway/PROJ-x/approvals.json, ~/.slipway/PROJ-x/review/<doc>.json) are never written by an agent, and agents
never call Slipway's write API. Agents answer comments in review/<doc>.replies.json instead.
Sandbox tickets (SBX-<n>, never a Jira key): any call that names one may read, but may not write anywhere except
~/.slipway/SBX-<n>/ and /tmp: no git or GitHub writes, no Jira, no worktrees, no headless agents, no merges.
"""
import datetime
import json
import os
import re
import shlex
import subprocess
import sys

HOME = os.path.expanduser("~")
CONFIG_FILE = os.path.join(HOME, ".claude/slipway.json")  # written by slipway install; the sandbox can't write it


def _config():
    try:
        with open(CONFIG_FILE) as f:
            c = json.load(f)
    except (OSError, ValueError):
        c = None
    return c if isinstance(c, dict) else {}


CONFIG = _config()


def _section(name):
    v = CONFIG.get(name)
    return v if isinstance(v, dict) else {}


def _project():
    tracker = _section("tracker")
    if tracker.get("type") == "github":
        return "GH"
    jira = tracker.get("jira") if isinstance(tracker.get("jira"), dict) else {}
    p = jira.get("project")
    return p if isinstance(p, str) and re.fullmatch(r"[A-Z][A-Z0-9]{1,9}", p) else "PROJ"


PROJECT = _project()  # tracker.jira.project, or GH for GitHub Issues; the same rule as slipway.keys


def _k(pattern):
    """Put the configured project into a pattern written with PROJ."""
    return pattern.replace("PROJ|SBX", PROJECT + "|SBX").replace("/PROJ-", "/" + PROJECT + "-")


def _host(url):
    m = re.match(r"^(?:https?://)?([^/:\s]+)", url) if isinstance(url, str) else None
    return m.group(1).lower() if m else None


WT_ROOT = os.path.abspath(os.path.expanduser(CONFIG.get("worktrees") or os.path.join(HOME, "slipway-wt")))
# the slipway repo (wherever it was cloned): ~/.claude/hooks/slipway-guard.py is a link into its hooks/
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
REPO_NAME = os.path.basename(REPO_ROOT)
# overridable only through the parent environment (the tests use temp files), never by an agent's shell
STOP_FILE = os.environ.get("SLIPWAY_GUARD_STOP_FILE") or os.path.join(HOME, ".slipway/STOP")
_targets = _section("branches").get("targets")
PROTECTED_BRANCHES = {"main", "master"} | {t for t in (_targets if isinstance(_targets, list) else []) if isinstance(t, str)}
SLIPWAY_BRANCH = re.compile(_k(r"^(fix|feat)/PROJ-\d+$"))
_extra_hosts = _section("gateway").get("extraAllowedHosts")
ALLOWED_HOSTS = tuple(h for h in (
    "github.com", "api.github.com", "raw.githubusercontent.com", "objects.githubusercontent.com",
    "registry.npmjs.org", "localhost", "127.0.0.1",
    _host((_section("tracker").get("jira") or {}).get("site") if isinstance(_section("tracker").get("jira"), dict) else None),
    _host(_section("gateway").get("anthropicBaseUrl")),
    *[_host(h) for h in (_extra_hosts if isinstance(_extra_hosts, list) else [])],
) if h)
SECRET_PATHS = (
    re.compile(r"(^|/)\.env(\.[^/]*)?$"), re.compile(r"(^|/)\.npmrc$"),
    re.compile(r"^" + re.escape(HOME) + r"/\.(aws|ssh)/"),
)
TRACKED_ENV = re.compile(r"(^|/)\.env(\.[^/]*)?$")  # .env* committed to a repo (e.g. .env.dist) are templates, not secrets


def is_tracked_env(path, cwd=None):
    """True for a .env* file git tracks and does not ignore: committed, so not a secret."""
    if not TRACKED_ENV.search(path):
        return False
    full = os.path.abspath(os.path.join(cwd or os.getcwd(), os.path.expanduser(path)))
    d, name = os.path.split(full)
    if not os.path.isdir(d):
        return False
    try:
        tracked = subprocess.run(["git", "-C", d, "ls-files", "--error-unmatch", "--", name],
                                 capture_output=True, timeout=5, check=False).returncode == 0
        ignored = subprocess.run(["git", "-C", d, "check-ignore", "-q", "--", name],
                                 capture_output=True, timeout=5, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
    return tracked and not ignored


PROTECTED_EDIT_PATHS = (
    re.compile(r"(^|/)\.github/"), re.compile(r"(^|/)\.aws/"),
    re.compile(r"(^|/)\.claude/settings(\.local)?\.json$"),
    re.compile(r"^" + re.escape(HOME) + r"/\.claude/hooks/"),
    # the slipway repo holds the real hook, settings and sandbox files (~/.claude only links to them)
    re.compile(r"^" + re.escape(REPO_ROOT) + r"/(hooks|settings)/"),
    re.compile(r"(^|/)skills/slipway/settings/"),
    re.compile(r"^" + re.escape(CONFIG_FILE) + r"$"),
    # Cursor's hooks, sandbox and CLI settings (~/.cursor/ and the per-worktree .cursor/sandbox.json)
    re.compile(r"(^|/)\.cursor/(hooks\.json|hooks/|sandbox\.json|cli-config\.json|cli\.json)"),
)
# written only by Slipway on the user's behalf (agents reply in review/<doc>.replies.json)
# also STOP (a stopped ticket can't unstop itself) and sessions.json (a run can't unregister itself from its ticket)
HUMAN_ONLY = re.compile(_k(r"(^|/)\.slipway/(((PROJ|SBX)-\d+/(approvals\.json|override\.json|run\.lock|STOP|sessions\.json|review/(?![^\s'\"/]*\.replies\.json)[^\s'\"/]+\.json|review/attachments(/|\b)))|coordinator/allow-always\.json|STOP(?=$|[\s'\"/;|&]))"))
# Slipway's launch token (~/.slipway/.ui-token): named directly, as a dotfile glob in ~/.slipway, or read by a recursive
# search / copy of ~/.slipway itself, or ~ or / as a whole (Grep, Glob and shell alike)
UI_TOKEN = re.compile(r"\.ui-token|\.slipway/\.[^\s/'\"]*[*?\[]|\.slipway/\*")
SLIPWAY_ROOT = os.path.join(HOME, ".slipway")
TOKEN_ANCESTORS = {SLIPWAY_ROOT, HOME, os.path.dirname(HOME), "/"}
RECURSIVE_READ = re.compile(r"\b(grep|egrep|rg|ag|ack|find|tar|zip|cp|rsync)\b[^|;&]*?\s(-[a-zA-Z]*[rRa][a-zA-Z]*\s+[^|;&]*)?(~|\$HOME|" + re.escape(HOME) + r")(/\.slipway)?/?(\s|$)")
SLIPWAY_UI_WRITE_API = re.compile(r"(127\.0\.0\.1|localhost)(:\d+)?/api/(gate|comment|kill-switch|run|runtime|models|answer|open|my-tickets|attach|terms?|lock-takeover|override)")
# redirects that write nothing anyone cares about (stderr into stdout, output thrown away)
HARMLESS_REDIRECT = re.compile(r"\d*>&\d+|&>\s*/dev/null|\d*>>?\s*/dev/null")
SANDBOX_KEY = re.compile(r"\bSBX-\d+\b")
SANDBOX_ALLOWED_WRITE = re.compile(r"^(" + re.escape(HOME) + r"/\.slipway/SBX-\d+(/|$)|/tmp/|/private/tmp/)")
GIT_READ = {"status", "log", "diff", "show", "rev-parse", "ls-files", "grep", "blame", "branch --show-current",
            "describe", "cat-file", "rev-list", "merge-base", "ls-tree", "shortlog"}
# state.json and log.md of a ticket are written only through `slipway state` (or legacy slipway-state.sh): atomic, checked;
# the human-only files above are written only by the user in Slipway. Reads are fine.
STATE_FILES = re.compile(_k(r"(^|/)\.slipway/(PROJ|SBX)-\d+/(state\.json|log\.md)(?![\w.-])"))
OWNED_FILES = re.compile(_k(r"(^|/)\.slipway/(PROJ|SBX)-\d+/(state\.json|log\.md|approvals\.json|override\.json|run\.lock)(?![\w.-])"))
BARE_FILES = re.compile(r"(?<![\w./-])(state\.json|log\.md|approvals\.json|override\.json|run\.lock)(?![\w.-])")
TICKET_DIR = re.compile(_k(r"(^|/)\.slipway/(PROJ|SBX)-\d+/?$"))
STATE_MSG = "state.json and log.md are written through slipway state (set / log), never by hand"
# commands that only read: naming a protected file is fine for them (a redirect or tee is checked separately)
PURE_READ = {"cat", "head", "tail", "grep", "egrep", "rg", "wc", "ls", "stat", "cut", "sort", "uniq", "diff", "jq",
             "test", "[", "date", "echo", "printf", "less", "more", "file", "tr", "basename", "dirname", "realpath", "sed"}
# wrappers that only run another command, and the shells whose -c string is a command line of its own
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PREFIX_WORDS = {"command": set(), "exec": set(), "nohup": set(), "time": set(), "builtin": set(), "env": {"-u", "-C", "-S"},
                "nice": {"-n"}, "xargs": {"-I", "-n", "-P", "-L", "-d", "-E", "-s"}, "timeout": {"-s", "-k", "--signal", "--kill-after"}}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
# git's global options come before the subcommand: `git -c k=v -C dir --no-pager push`
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--exec-path"}
GIT_FLAG_OPTS = {"--no-pager", "--paginate", "-p", "-P", "--no-replace-objects", "--bare", "--literal-pathspecs",
                 "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs", "--no-optional-locks", "--no-advice"}
# the run lock (~/.slipway/<KEY>/run.lock): what changes a ticket needs it for, and when it counts as abandoned
# Supports both the Python `slipway` CLI and legacy `.sh` helper scripts.
LOCK_GUARDED = re.compile(
    r"(?:run-agent|bundled-review)\.sh"
    r"|slipway-state\.sh\s+set"
    r"|slipway-rounds\.sh\s+\S+\s+\S+\s+\S+\s+take"
    r"|\bslipway\s+(?:run-agent|review|merge)\b"
    r"|\bslipway\s+state\s+set\b"
    r"|\bslipway\s+rounds\s+\S+\s+\S+\s+\S+\s+take\b"
    r"|\bgit\b[^|;&]*\s(?:commit|push|merge|rebase|cherry-pick|am|apply)\b"
)
LOCK_KEY_CMDS = re.compile(
    r"slipway-state\.sh|slipway-rounds\.sh|run-agent\.sh|bundled-review\.sh"
    r"|\bslipway\s+(?:state|rounds|run-agent|review|merge|lock)\b"
)
SANDBOX_FORBIDDEN_CMDS = re.compile(
    r"(worktree|slipway-merge|run-agent|bundled-review|review-threads|slipway-pr)[\w.-]*\.sh"
    r"|\bslipway\s+(?:worktree|merge|run-agent|review|review-threads|pr-snapshot|pr-comments)\b"
)
MERGE_CMD = re.compile(r"slipway-merge\.sh|\bslipway\s+merge\b")
LOCK_TAKEOVER_CMD = re.compile(r"\bslipway\s+lock\s+take-?over\b")
KEY_IN = re.compile(_k(r"\b((?:PROJ|SBX)-\d+)\b"))
LOCK_STALE_S = 1800
# Bash writes to guarded paths (so the file-tool rules can't be bypassed with sed/cat/mv)
BASH_WRITE = re.compile(r"(>>?|\bsed\s+-i|\btee\b|\bmv\b|\bcp\b|\brm\b|\bchmod\b|\bln\b|\btruncate\b)")
BASH_GUARDED = re.compile(r"\.claude/(settings(\.local)?\.json|hooks/)|(^|[\s/'\"])\.(github|aws)/"
                          r"|" + re.escape(REPO_NAME) + r"/(hooks|settings)/|skills/slipway/settings/"
                          r"|\.claude/slipway\.json"
                          r"|\.cursor/(hooks\.json|hooks/|sandbox\.json|cli-config\.json|cli\.json)")


GUARD_LOG = os.environ.get("SLIPWAY_GUARD_LOG") or os.path.join(HOME, ".slipway/guard.log")  # deny/ask decisions, read by Slipway
CTX = {}  # the current call (tool, cwd, short input), set in main()
CURSOR = False  # the call came from Cursor (its payload has cursor_version); set in main()


def log_decision(kind, reason):
    """Append one JSON line per deny/ask. Observability only: never let logging change a decision."""
    try:
        os.makedirs(os.path.dirname(GUARD_LOG), exist_ok=True)
        if os.path.exists(GUARD_LOG) and os.path.getsize(GUARD_LOG) > 5_000_000:
            os.replace(GUARD_LOG, GUARD_LOG + ".1")
        line = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),  # noqa: UP017
                "decision": kind, "reason": reason, **CTX}
        with open(GUARD_LOG, "a") as f:
            f.write(json.dumps(line) + "\n")
    except Exception:  # noqa: BLE001, S110
        pass


def decide(kind, reason):
    if CURSOR and kind == "ask":
        kind, reason = "deny", f"{reason} (needs your OK, which Cursor can't ask for here: run it yourself)"
    log_decision(kind, reason)
    if CURSOR:
        print(json.dumps({"permission": kind, "user_message": f"slipway-guard: {reason}", "agent_message": f"slipway-guard: {reason}"}))
    else:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": kind,
            "permissionDecisionReason": f"slipway-guard: {reason}"}}))
    sys.exit(0)


def allow():
    # Cursor's failClosed hooks treat no output as a failure, so allow must be said out loud there
    if CURSOR:
        print(json.dumps({"permission": "allow"}))
    sys.exit(0)


CURSOR_TOOLS = {"Shell": "Bash", "StrReplace": "Edit", "EditNotebook": "NotebookEdit", "Delete": "Write"}


def from_cursor(data):
    """A Cursor payload as (tool, tool_input, cwd) in Claude Code's terms. Cursor leaves cwd empty and names the
    workspace in workspace_roots; MCP tools come as MCP:<name>, with their input sometimes as a JSON string."""
    tool = data.get("tool_name", "")
    tin = data.get("tool_input") or {}
    if isinstance(tin, str):
        try:
            tin = json.loads(tin)
        except ValueError:
            tin = {"raw": tin}
    tin = dict(tin) if isinstance(tin, dict) else {"raw": str(tin)}
    if tool.startswith("MCP:"):
        tool = "mcp__cursor__" + tool[4:]
    tool = CURSOR_TOOLS.get(tool, tool)
    if tool in ("Edit", "Write", "Read") and not tin.get("file_path"):
        tin["file_path"] = tin.get("path") or tin.get("target_file") or ""
    if tool == "NotebookEdit" and not tin.get("notebook_path"):
        tin["notebook_path"] = tin.get("target_notebook") or ""
    if tool in ("Grep", "Glob"):
        tin.setdefault("path", tin.get("target_directory"))
        tin.setdefault("glob", tin.get("glob_pattern"))
    roots = data.get("workspace_roots") or []
    cwd = tin.get("cwd") or tin.get("working_directory") or data.get("cwd") or (roots[0] if roots else "")
    return tool, tin, cwd


def in_slipway(path):
    return bool(path) and os.path.abspath(path).startswith(WT_ROOT + os.sep)


def escalate(slipway, reason):
    decide("deny" if slipway else "ask", reason)


def split_commands(text):
    """Split a command line on && || ; | and newlines, but not inside quotes (so `bash -c 'cd x && git push'` stays one
    command), and treat a heredoc body as its own lines. With an unbalanced quote it falls back to splitting
    everywhere, which can only make the policy checks stricter."""
    parts, buf, heredocs = [], [], []
    q = None
    i, n = 0, len(text)

    def flush():
        s = "".join(buf).strip()
        if s:
            parts.append(s)
        buf.clear()

    while i < n:
        c = text[i]
        if q:
            buf.append(c)
            if c == "\\" and q == '"' and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if c == q:
                q = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            buf.append(c)
            buf.append(text[i + 1])
            i += 2
            continue
        if c in "'\"":
            q = c
            buf.append(c)
            i += 1
            continue
        if c == "<" and text.startswith("<<", i) and not text.startswith("<<<", i):
            m = re.match(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1", text[i:])
            if m:
                heredocs.append(m.group(2))
            buf.append(c)
            i += 1
            continue
        if c == "\n":
            flush()
            i += 1
            while heredocs:  # the body of each heredoc started on that line: lines of their own, up to the terminator
                term = heredocs.pop(0)
                while i < n:
                    j = text.find("\n", i)
                    j = n if j < 0 else j
                    line = text[i:j]
                    i = min(j + 1, n)
                    if line.strip() == term:
                        break
                    if line.strip():
                        parts.append(line.strip())
            continue
        if text.startswith("&&", i) or text.startswith("||", i):
            flush()
            i += 2
            continue
        if c in ";|":
            flush()
            i += 1
            continue
        buf.append(c)
        i += 1
    flush()
    if q is not None:
        return [p.strip() for p in re.split(r"&&|\|\||[;|\n]", text) if p.strip()]
    return parts


def drop_prefix(args):
    """Strip env assignments and the wrappers that only run another command (command, exec, env, nohup, time, nice, xargs)."""
    while args:
        if ENV_ASSIGN.match(args[0]):
            args = args[1:]
            continue
        takes = PREFIX_WORDS.get(os.path.basename(args[0]))
        if takes is None:
            break
        rest = args[1:]
        while rest and rest[0].startswith("-") and len(rest[0]) > 1:
            rest = rest[2:] if rest[0] in takes else rest[1:]
        if os.path.basename(args[0]) == "timeout":
            rest = rest[1:]  # the duration
        args = rest
    return args


def is_shell_c(args):
    return os.path.basename(args[0]) in SHELLS and any(a.startswith("-") and not a.startswith("--") and "c" in a[1:] for a in args[1:])


def segments(command, depth=0):
    """Split a shell command line into simple commands (good enough for policy checks). Wrappers are looked through, and
    `bash -c '<cmd>'` or `eval <cmd>` also yields the commands inside it (before itself), so the rules see what runs."""
    for part in split_commands(command):
        try:
            args = shlex.split(part)
        except ValueError:
            args = part.split()
        args = drop_prefix(args)
        if not args:
            continue
        base = os.path.basename(args[0])
        if depth < 4 and base in SHELLS:
            for i, a in enumerate(args[1:], 1):
                if a.startswith("-") and not a.startswith("--") and "c" in a[1:] and i + 1 < len(args):
                    yield from segments(args[i + 1], depth + 1)
                    break
        elif depth < 4 and base == "eval":
            yield from segments(" ".join(args[1:]), depth + 1)
        yield args


def git_branch(directory):
    try:
        out = subprocess.run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"],
                             capture_output=True, text=True, timeout=5, check=False)
        return out.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def git_strip(args, workdir):
    """Drop git's global options (-C <dir>, -c k=v, --git-dir, --work-tree, --no-pager, ...) so args[1] is the subcommand.
    -C and --work-tree also move the working directory the rules look at."""
    i = 1
    while i < len(args):
        a = args[i]
        if a in GIT_VALUE_OPTS and i + 1 < len(args):
            if a in ("-C", "--work-tree"):
                workdir = os.path.join(workdir, os.path.expanduser(args[i + 1]))
            i += 2
        elif "=" in a and a.split("=", 1)[0] in GIT_VALUE_OPTS:
            if a.startswith("--work-tree="):
                workdir = os.path.join(workdir, os.path.expanduser(a.split("=", 1)[1]))
            i += 1
        elif a in GIT_FLAG_OPTS:
            i += 1
        else:
            break
    return workdir, [args[0]] + args[i:]


def check_git(args, workdir, slipway):
    workdir, args = git_strip(args, workdir)
    slipway = slipway or in_slipway(workdir)
    if len(args) < 2:
        return
    sub, rest = args[1], args[2:]
    if sub == "push":
        if any(a in ("-f", "--force", "--force-with-lease", "--mirror", "--all", "-d", "--delete")
               or a.startswith("--force") for a in rest):
            decide("deny", "force/mirror/delete pushes are never allowed")
        positional = [a for a in rest if not a.startswith("-")]
        refspecs = positional[1:]
        if any(r.startswith("+") for r in refspecs):
            decide("deny", "force refspec (+) is never allowed")
        branch = git_branch(workdir)
        targets = [r.split(":")[-1].replace("refs/heads/", "") for r in refspecs] or [branch]
        targets = [branch if t == "HEAD" else t for t in targets]
        if "--no-verify" in rest and slipway:
            decide("deny", "pushes in /slipway worktrees must run the repo's git hooks")
        if any(t in PROTECTED_BRANCHES for t in targets):
            decide("deny", f"push to protected branch {targets} is never allowed")
        if slipway and not all(SLIPWAY_BRANCH.match(t) for t in targets):
            decide("deny", f"/slipway may only push fix|feat/{PROJECT}-<main ticket>, not {targets}")
    elif sub == "commit" and "--no-verify" in rest and slipway:
        decide("deny", "commits in /slipway worktrees must run the repo's git hooks")
    elif sub == "reset" and "--hard" in rest and not in_slipway(workdir):
        escalate(slipway, "git reset --hard outside a /slipway worktree")
    elif sub == "clean" and any(a.startswith("-") and "f" in a for a in rest) and not in_slipway(workdir):
        escalate(slipway, "git clean -f outside a /slipway worktree")
    elif sub in ("checkout", "switch") and slipway and not in_slipway(workdir):
        decide("deny", "/slipway must not change branches outside its worktree")


def check_gh(args):
    joined = " ".join(args)
    if args[1:3] == ["pr", "merge"]:
        decide("deny", "agents never run gh pr merge directly; use /slipway <KEY> merge (the merge-target PR only)")
    if args[1:3] == ["pr", "review"] and any(a in ("--approve", "-a") for a in args):
        decide("deny", "agents never approve PRs")
    if args[1:2] == ["api"]:
        if re.search(r"resolveReviewThread|mergePullRequest|enablePullRequestAutoMerge", joined):
            decide("deny", "agents never resolve threads or merge")
        if re.search(r"addPullRequestReview|submitPullRequestReview", joined) and "APPROVE" in joined:
            decide("deny", "agents never approve PRs")
        if re.search(r"/merge\b", joined) and re.search(r"-X\s*PUT|--method\s+PUT", joined):
            decide("deny", "agents never merge PRs")
        if re.search(r"-X\s*DELETE|--method\s+DELETE", joined):
            decide("ask", "gh api DELETE")
    if args[1:3] in (["repo", "delete"], ["release", "delete"]):
        decide("deny", "destructive gh command")
    if args[1:2] == ["issue"] and args[2:3] and args[2] not in ("view", "list", "status"):
        decide("deny", "the issue is the business ticket: agents only read it (gh issue view/list)")


def slipway_dir():
    return os.environ.get("SLIPWAY_GUARD_SLIPWAY_DIR") or os.path.join(HOME, ".slipway")  # override: tests only


def registered_sessions(key):
    try:
        with open(os.path.join(slipway_dir(), key, "sessions.json")) as f:
            return {str(x) for x in json.load(f)}
    except (OSError, ValueError, TypeError):
        return set()


def stopped_ticket(cwd, session):
    """The key of a stopped ticket this call belongs to, or None."""
    try:
        keys = [d for d in os.listdir(slipway_dir()) if re.fullmatch(_k(r"(PROJ|SBX)-\d+"), d) and os.path.exists(os.path.join(slipway_dir(), d, "STOP"))]
    except OSError:
        return None
    real = os.path.realpath(cwd) if cwd else ""
    for key in keys:
        if session and session in registered_sessions(key):
            return key
        if real.startswith(WT_ROOT + os.sep) and os.path.basename(real.rstrip(os.sep)) == key:
            return key
        if re.search(re.escape(WT_ROOT) + r"/[^/]+/" + re.escape(key) + r"(/|$)", real):
            return key
    return None


def sandbox_sessions():
    """Session ids Slipway registered for sandbox tickets (~/.slipway/SBX-<n>/sessions.json: a JSON list)."""
    ids = set()
    root = slipway_dir()
    try:
        for d in os.listdir(root):
            if SANDBOX_KEY.fullmatch(d):
                try:
                    with open(os.path.join(root, d, "sessions.json")) as f:
                        ids.update(str(x) for x in json.load(f))
                except (OSError, ValueError, TypeError):
                    pass
    except OSError:
        pass
    return ids


def acts_on_sandbox(tool, tin, cwd, session):
    """Whether this call works for a sandbox ticket: a registered sandbox session, or the target names an SBX key.
    For file writes only the path counts (not the content), so code and docs may still mention SBX keys."""
    if session and session in sandbox_sessions():
        return True
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Read"):
        target = tin.get("file_path") or tin.get("notebook_path") or ""
    elif tool == "Bash":
        target = tin.get("command", "")
    else:
        target = json.dumps(tin)
    return bool(SANDBOX_KEY.search(target + " " + cwd))


def check_sandbox(tool, tin, cwd, session=""):
    """SBX tickets are rehearsals: reading is fine, nothing may leave ~/.slipway/SBX-<n>/ or /tmp."""
    if not acts_on_sandbox(tool, tin, cwd, session):
        return
    if tool.startswith("mcp__"):
        decide("deny", "sandbox ticket: no Jira or other MCP calls")
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = os.path.abspath(os.path.join(cwd, os.path.expanduser(tin.get("file_path") or tin.get("notebook_path") or "")))
        if not SANDBOX_ALLOWED_WRITE.match(path):
            decide("deny", f"sandbox ticket: writes only inside ~/.slipway/SBX-<n>/ or /tmp, not {path}")
    if tool != "Bash":
        return
    cmd = tin.get("command", "")
    if SANDBOX_FORBIDDEN_CMDS.search(cmd):
        decide("deny", "sandbox ticket: no worktrees, headless agents, PRs, threads or merges")
    for args in segments(cmd):
        while args and re.match(r"^[A-Z_][A-Z0-9_]*=", args[0]):
            args = args[1:]
        if not args:
            continue
        if args[0] == "git":
            rest = list(args[1:])
            if "-C" in rest:  # drop the -C <dir> pair
                i = rest.index("-C")
                rest = rest[:i] + rest[i + 2:]
            words = [a for a in rest if not a.startswith("-") and not a.startswith("#")]
            sub = "branch --show-current" if words[:1] == ["branch"] and "--show-current" in rest else (words[0] if words else "")
            if sub not in GIT_READ:
                decide("deny", f"sandbox ticket: git {sub or '(no subcommand)'} is not a read")
        if args[0] == "gh":
            joined = " ".join(args)
            read = re.match(r"gh (pr (view|list|checks|diff)|issue (view|list)|repo view|run (view|list)|auth status)\b", joined)
            api_get = args[1:2] == ["api"] and not re.search(r"(-X|--method)\s*(POST|PUT|PATCH|DELETE)|\s-(f|F)\s|--field|--raw-field|--input", joined)
            if not (read or api_get):
                decide("deny", "sandbox ticket: GitHub is read-only")
        if args[0] in ("curl", "wget") and re.search(r"\s(-X\s*(POST|PUT|PATCH|DELETE)|-d|--data\S*|-F|--form)(\s|$)", " " + " ".join(args)):
            decide("deny", "sandbox ticket: no network writes")
    sandbox_shell_writes(cmd, cwd)


INTERPRETERS = {"python", "python3", "node", "perl", "ruby", "sh", "bash", "zsh"}
FILE_WRITERS = {"cp", "mv", "ln", "touch", "mkdir", "rm", "truncate", "chmod", "tee", "install", "rsync"}
SYSTEM_PATH = re.compile(r"^/(usr|bin|sbin|dev|System|Library|opt/homebrew)(/|$)")


def sandbox_shell_writes(cmd, cwd):
    """A sandbox ticket's shell may write only in ~/.slipway/SBX-<n>/ or /tmp. Follows `cd` per segment; the write
    targets are redirects, tee and the operands of file commands (echo/printf text is not a target). A script
    (python -, node -e, a heredoc, ...) may run only from an allowed folder and may not name a path outside it."""
    allowed = lambda x: bool(SANDBOX_ALLOWED_WRITE.match(x))
    resolve = lambda wd, t: os.path.abspath(os.path.join(wd, os.path.expanduser(t.strip("'\"").replace("$HOME", HOME))))
    deny = lambda why: decide("deny", f"sandbox ticket: {why}")
    workdir, heredoc, body_of = cwd, None, None
    for raw in [x.strip() for x in re.split(r"&&|\|\||[;|\n]", cmd)]:
        if heredoc:  # a heredoc body: data for the command that reads it
            if raw == heredoc:
                heredoc = None
            elif body_of:
                for t in re.findall(r"(?:~|\$HOME)/[^\s'\"),]*|(?<![\w.])/[A-Za-z][^\s'\"),]*", raw):
                    x = resolve(body_of, t)
                    if not allowed(x) and not SYSTEM_PATH.match(x):
                        deny(f"a script may not name a path outside ~/.slipway/SBX-<n>/ or /tmp ({t})")
            continue
        if not raw:
            continue
        m = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", raw)
        heredoc = m.group(1) if m else None
        try:
            args = shlex.split(raw)
        except ValueError:
            args = raw.split()
        while args and re.match(r"^[A-Z_][A-Z0-9_]*=", args[0]):
            args = args[1:]
        if not args:
            continue
        prog = os.path.basename(args[0])
        if prog == "cd":
            workdir = resolve(workdir, args[1]) if len(args) > 1 else HOME
            continue
        body_of = None
        w = HARMLESS_REDIRECT.sub(" ", raw)
        targets = [resolve(workdir, t) for t in re.findall(r"(?<![<\d])>>?\s*([^\s|;&<>]+)", w)]
        if prog in FILE_WRITERS or (prog == "sed" and any(a.startswith("-i") for a in args)):
            ops = [a for a in args[1:] if not a.startswith("-")]
            if prog in ("cp", "mv", "ln", "install", "rsync"):
                ops = ops[-1:]
            elif prog == "sed":
                ops = ops[1:]
            targets += [resolve(workdir, a) for a in ops]
        script = prog in INTERPRETERS and (heredoc or any(a in ("-", "-c", "-e") for a in args[1:]))
        if script:
            if not allowed(workdir + "/"):
                deny("run scripts from ~/.slipway/SBX-<n>/ (cd there first)")
            body_of = workdir if heredoc else None
            for t in re.findall(r"(?:~|\$HOME)/[^\s'\"),]*|(?<![\w.])/[A-Za-z][^\s'\"),]*", " ".join(args[1:])):
                x = resolve(workdir, t)
                if not allowed(x) and not SYSTEM_PATH.match(x):
                    deny(f"a script may not name a path outside ~/.slipway/SBX-<n>/ or /tmp ({t})")
        bad = [x for x in targets if not allowed(x)]
        if bad:
            deny(f"shell writes only inside ~/.slipway/SBX-<n>/ or /tmp, not {bad[0]}")


def _resolve(workdir, tok):
    return os.path.abspath(os.path.join(workdir, os.path.expanduser(tok.strip("'\"").replace("$HOME", HOME))))


def write_targets(args, workdir):
    """The paths one simple command writes: redirect targets, the operands of tee/mv/rm/touch/..., the last operand of
    cp/ln/install/rsync, and the files of sed -i."""
    prog = os.path.basename(args[0])
    text = HARMLESS_REDIRECT.sub(" ", " ".join(args))
    targets = [_resolve(workdir, t) for t in re.findall(r"(?<![<\d])>>?\s*([^\s|;&<>]+)", text)]
    ops = [a for a in args[1:] if not a.startswith("-")]
    if prog in ("cp", "install", "rsync", "ln"):
        targets += [_resolve(workdir, ops[-1])] if ops else []
    elif prog in ("mv", "rm", "tee", "truncate", "chmod", "touch"):
        targets += [_resolve(workdir, a) for a in ops]
    elif prog == "sed" and any(a.startswith("-i") for a in args[1:]):
        targets += [_resolve(workdir, a) for a in ops[1:]]
    return targets


def check_protected_writes(cmd, cwd):
    """state.json and log.md only through slipway state (or legacy slipway-state.sh); approvals, override and the run
    lock only by the user in Slipway. Follows `cd`, looks inside `bash -c` and heredoc scripts, and lets plain reads through."""
    workdir = cwd or os.getcwd()
    for args in segments(cmd):
        prog = os.path.basename(args[0])
        if prog == "cd":
            workdir = _resolve(workdir, args[1]) if len(args) > 1 else HOME
            continue
        for target in write_targets(args, workdir):
            if HUMAN_ONLY.search(target):
                decide("deny", "shell write to an approvals, override, lock or review-comments file: only you write those, in Slipway")
            if STATE_FILES.search(target):
                decide("deny", STATE_MSG)
        if prog in PURE_READ or prog == "eval" or is_shell_c(args):
            continue  # a read, or a shell whose -c string was already checked on its own
        if OWNED_FILES.search(" ".join(args)) or (TICKET_DIR.search(os.path.abspath(workdir)) and BARE_FILES.search(" ".join(args))):
            decide("deny", "a command or script naming state.json, log.md, approvals.json, override.json or run.lock may not run: "
                           "use slipway state for state and log; approvals and overrides are yours, in Slipway")


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False


def _ancestors():
    pids, pid = set(), os.getpid()
    for _ in range(40):
        try:
            pid = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, timeout=3, check=False).stdout.strip() or 0)
        except Exception:  # noqa: BLE001
            break
        if pid <= 1:
            break
        pids.add(pid)
    return pids


def check_lock(cmd, cwd):
    """One owner per ticket: while a live ~/.slipway/<KEY>/run.lock belongs to someone else, this call may not change the
    ticket (headless agents, commits and pushes in its worktree, state writes). The owner is the run whose environment
    says so (SLIPWAY_LOCK_OWNER, set by Slipway) or whose process started this one."""
    if not LOCK_GUARDED.search(cmd):
        return
    m = re.search(re.escape(WT_ROOT) + _k(r"/[^/]+/((?:PROJ|SBX)-\d+)(?:/|\b)"), f"{cwd} {cmd}")
    if not m and LOCK_KEY_CMDS.search(cmd):
        m = KEY_IN.search(cmd)
    if not m:
        return
    key = m.group(1)
    path = os.path.join(slipway_dir(), key, "run.lock")
    try:
        with open(path) as f:
            lock = json.load(f)
        heartbeat = datetime.datetime.fromisoformat(str(lock["heartbeat"]).replace("Z", "+00:00"))  # noqa: FURB162
    except (OSError, ValueError, KeyError, TypeError):
        return
    age = (datetime.datetime.now(datetime.timezone.utc) - heartbeat).total_seconds()  # noqa: UP017
    if not _alive(lock.get("pid")) or age > LOCK_STALE_S:
        return  # abandoned: anyone may take it
    if os.environ.get("SLIPWAY_LOCK_OWNER") == lock.get("owner") or lock.get("pid") in _ancestors():
        try:  # the owner is at work: keep the lock fresh
            lock["heartbeat"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w") as f:
                json.dump(lock, f)
                f.write("\n")
            os.replace(tmp, path)
        except OSError:
            pass
        return
    decide("deny", f"{key} is held by {lock.get('owner')} since {lock.get('startedAt')} ({lock.get('what')}): it may change only there. "
                   "Tell the user; they can press Take over in Slipway")


def check_bash(cmd, cwd, slipway):
    if re.search(r"security\s+find-(generic|internet)-password[^|;&]*\s-w", cmd):
        decide("deny", "reading Keychain secrets is reserved for the apiKeyHelper")
    if re.search(r"\bSLIPWAY_LOCK_(OWNER|PID)=", cmd):
        decide("deny", "an agent never sets the run lock's owner")
    if LOCK_TAKEOVER_CMD.search(cmd):
        decide("deny", "taking over a live run lock is reserved for the user in Slipway")
    check_protected_writes(cmd, cwd)
    check_lock(cmd, cwd)
    if re.search(r"(^|[\s/])rm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)\s+(/|~|\$HOME|\.\.)(\s|/?$)", cmd):
        decide("deny", "rm -rf on / ~ $HOME or ..")
    for url_host in re.findall(r"(?:curl|wget)\b[^|;&]*?https?://([^/\s:'\"]+)", cmd):
        if not url_host.endswith(ALLOWED_HOSTS):
            escalate(slipway, f"network call to non-allowlisted host {url_host}")
    secret_read = (r"\b(?:cat|less|head|tail|more|cp|base64|grep|sed|awk|source)\b[^|;&]*?"
                   r"((?:\S*/)?\.(?:env|npmrc)(?:\.[\w.-]+)?|~/\.(?:aws|ssh)/\S*)(?=[\s'\"]|$)")
    for path in re.findall(secret_read, cmd):
        if not is_tracked_env(path, cwd):
            escalate(slipway, f"reading a secrets file ({path})")
    wcmd = HARMLESS_REDIRECT.sub(" ", cmd)  # "2>&1" or ">/dev/null" is not a write to a guarded file
    if BASH_WRITE.search(wcmd) and HUMAN_ONLY.search(wcmd):
        decide("deny", "shell write to an approvals or review-comments file: only you write those, in Slipway")
    if SLIPWAY_UI_WRITE_API.search(cmd):
        decide("deny", "agents never press Slipway buttons or open its terminals (gate, comment, run, answer, open, term)")
    if BASH_WRITE.search(wcmd) and BASH_GUARDED.search(wcmd):
        escalate(slipway, "shell write to a guarded path (.claude settings/hooks, slipway hooks/settings, .github, .aws)")
    if MERGE_CMD.search(cmd):
        # Only the user's main session (skill slipway-merge) may merge, never an agent in a worktree.
        if slipway or re.search(r"\bcd\s+\S*" + re.escape(os.path.basename(WT_ROOT)), cmd):
            decide("deny", "slipway merge may only run from your main session, not from an agent worktree")
        if "slipway-merge.sh" in cmd and re.search(r"(>>?|\bsed\s+-i|\btee\b|\bmv\b|\bcp\b|\brm\b|\bchmod\b)", cmd):
            escalate(slipway, "changing slipway-merge.sh")
    workdir = cwd
    for args in segments(cmd):
        while args and re.match(r"^[A-Z_][A-Z0-9_]*=", args[0]):  # env prefixes
            args = args[1:]
        if not args:
            continue
        prog = os.path.basename(args[0])
        if prog == "cd" and len(args) > 1:
            workdir = os.path.join(workdir, os.path.expanduser(args[1]))
            slipway = slipway or in_slipway(workdir)
        elif prog == "git":
            check_git(args, workdir, slipway or in_slipway(workdir))
        elif prog == "gh":
            check_gh(args)
        elif prog in ("claude", "agent") and any(a in ("-p", "--print") for a in args[1:]) and (slipway or KEY_IN.search(cmd)):
            decide("deny", "headless agents start only through slipway run-agent / slipway review (which enforce sandboxing and round limits)")


def check_file(tool, path, slipway):
    candidates = [path]
    if path:
        try:
            full = os.path.realpath(os.path.expanduser(path))
            if full != path:
                candidates.append(full)
        except OSError:
            pass
    for p in candidates:
        if tool != "Read" and HUMAN_ONLY.search(p):
            decide("deny", f"{tool} on {path}: approvals, overrides, the run lock and review comments are written only by you, in Slipway")
        if tool != "Read" and STATE_FILES.search(p):
            decide("deny", f"{tool} on {path}: {STATE_MSG}")
        if any(pat.search(p) for pat in SECRET_PATHS) and not is_tracked_env(p):
            escalate(slipway, f"{tool} on a secrets file {path}")
        if tool != "Read" and any(pat.search(p) for pat in PROTECTED_EDIT_PATHS):
            escalate(slipway or in_slipway(p), f"{tool} on protected path {path}")


def check_atlassian(tool, tin):
    if tool.endswith("executeDestructive"):
        decide("deny", "destructive Atlassian operations are never allowed")
    fmt = tin.get("contentFormat")
    has_desc = "description" in tin or "description" in (tin.get("fields") or {})
    if tool.endswith(("createJiraIssue", "editJiraIssue")) and has_desc and fmt != "html":
        decide("deny", "Jira descriptions must be written with contentFormat: html (markdown flattens the template)")
    if tool.endswith("transitionJiraIssue") and re.search(r"done|closed|resolved", str(tin.get("transitionName", "")), re.IGNORECASE):
        decide("ask", "moving a ticket to Done is your manual step")


def check_ui_token(tool, tin, cwd):
    """Agents never read or change Slipway's launch token. It is what lets the page's buttons act."""
    # what the call reads or writes, never the content it writes (code and docs may mention the file)
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Read"):
        raw_t = str(tin.get("file_path") or tin.get("notebook_path") or "")
        target = raw_t
        if raw_t:
            try:
                resolved = os.path.realpath(os.path.join(cwd or "", os.path.expanduser(raw_t)))
                if resolved != raw_t:
                    target = f"{raw_t} {resolved}"
            except OSError:
                pass
    elif tool in ("Grep", "Glob"):
        target = " ".join(str(tin.get(k) or "") for k in ("path", "pattern", "glob"))
    elif tool == "Bash":
        target = str(tin.get("command") or "")
    else:
        target = ""  # free text (a plan, an agent prompt, an MCP body) may mention the file: it reads nothing
    if UI_TOKEN.search(target):
        decide("deny", "Slipway's launch token (~/.slipway/.ui-token) is yours only")
    if tool in ("Grep", "Glob"):
        root = os.path.abspath(os.path.join(cwd, os.path.expanduser(tin.get("path") or cwd)))
        if root in TOKEN_ANCESTORS:
            decide("deny", "searching all of ~/.slipway (or ~) would read Slipway's launch token; search a ticket folder instead")
    if tool == "Bash" and RECURSIVE_READ.search(tin.get("command", "")):
        decide("deny", "a recursive read of ~/.slipway (or ~) would include Slipway's launch token; name a ticket folder instead")


def main():
    global CURSOR
    data = json.load(sys.stdin)
    CURSOR = "cursor_version" in data
    if CURSOR:
        tool, tin, cwd = from_cursor(data)
    else:
        tool, tin, cwd = data.get("tool_name", ""), data.get("tool_input") or {}, data.get("cwd")
    cwd = cwd or os.getcwd()
    session = data.get("session_id") or data.get("conversation_id") or ""
    CTX.update(tool=tool, cwd=cwd, session=session)
    if os.path.exists(STOP_FILE):
        decide("deny", f"kill switch {STOP_FILE} is present; remove it to resume")
    stopped = stopped_ticket(cwd, session)
    if stopped:
        decide("deny", f"{stopped} is stopped in Slipway; press Resume there to continue")
    slipway = in_slipway(cwd)
    CTX.update(input=str(tin.get("command") or tin.get("file_path") or tin.get("name") or "")[:300])
    check_ui_token(tool, tin, cwd)
    check_sandbox(tool, tin, cwd, session)
    if tool == "Bash":
        check_bash(tin.get("command", ""), cwd, slipway)
    elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Read"):
        path = tin.get("file_path") or tin.get("notebook_path") or ""
        check_file(tool, os.path.abspath(os.path.expanduser(path)), slipway or in_slipway(path))
    elif tool.startswith(("mcp__atlassian__", "mcp__cursor__")):
        check_atlassian(tool, tin)
    allow()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed inside /slipway worktrees, open elsewhere
        try:
            if in_slipway(CTX.get("cwd") or os.getcwd()):
                decide("deny", f"guard error, failing closed: {exc}")
            allow()
        finally:
            sys.exit(0)
