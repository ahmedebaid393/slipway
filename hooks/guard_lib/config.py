"""Configuration, compiled patterns, and environment helpers for slipway-guard."""
from __future__ import annotations

import json
import os
import re
import stat
from typing import Any

HOME = os.path.expanduser("~")
CONFIG_FILE = os.path.join(HOME, ".claude/slipway.json")  # written by slipway install; the sandbox can't write it


def _config() -> dict[str, Any]:
    try:
        with open(CONFIG_FILE) as f:
            c = json.load(f)
    except (OSError, ValueError):
        c = None
    return c if isinstance(c, dict) else {}


CONFIG = _config()


def _section(name: str) -> dict[str, Any]:
    v = CONFIG.get(name)
    return v if isinstance(v, dict) else {}


def _project() -> str:
    tracker = _section("tracker")
    if tracker.get("type") == "github":
        return "GH"
    jira = tracker.get("jira") if isinstance(tracker.get("jira"), dict) else {}
    p = jira.get("project")
    return p if isinstance(p, str) and re.fullmatch(r"[A-Z][A-Z0-9]{1,9}", p) else "PROJ"


PROJECT = _project()  # tracker.jira.project, or GH for GitHub Issues; the same rule as slipway.keys


def _k(pattern: str) -> str:
    """Put the configured project into a pattern written with PROJ."""
    return pattern.replace("PROJ|SBX", PROJECT + "|SBX").replace("/PROJ-", "/" + PROJECT + "-")


def _host(url: Any) -> str | None:
    m = re.match(r"^(?:https?://)?([^/:\s]+)", url) if isinstance(url, str) else None
    return m.group(1).lower() if m else None


WT_ROOT = os.path.abspath(os.path.expanduser(CONFIG.get("worktrees") or os.path.join(HOME, "slipway-wt")))
WT_ROOT_REAL = os.path.realpath(WT_ROOT)
# the slipway repo (wherever it was cloned): hooks/guard_lib/config.py sits two levels under the repo root
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
REPO_NAME = os.path.basename(REPO_ROOT)
# overridable only through the parent environment (the tests use temp files), never by an agent's shell
STOP_FILE = os.environ.get("SLIPWAY_GUARD_STOP_FILE") or os.path.join(HOME, ".slipway/STOP")
GUARD_LOG = os.environ.get("SLIPWAY_GUARD_LOG") or os.path.join(HOME, ".slipway/guard.log")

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
    re.compile(r"(^|/)\.env(\.[^/]*)?$", re.IGNORECASE),
    re.compile(r"(^|/)\.envrc$", re.IGNORECASE),
    re.compile(r"(^|/)\.npmrc$", re.IGNORECASE),
    re.compile(r"(^|/)\.(netrc|git-credentials)$", re.IGNORECASE),
    re.compile(r"^" + re.escape(HOME) + r"/(\.(aws|ssh)|\.config/gh|Library/Keychains)(/|$)", re.IGNORECASE),
)
# Explicitly approved placeholder-only templates; git tracking alone NEVER implies safety.
APPROVED_ENV_TEMPLATES = frozenset({
    ".env.example",
    ".env.sample",
    ".env.dist",
    ".env.template",
})


def is_approved_env_template(path: str, cwd: str | None = None) -> bool:
    """True only when `path` resolves to an existing regular, non-symlink approved template.

    Rejects symlinks (both the file itself and any symlinked path component relative to
    `cwd`), missing or non-regular files, and any target whose resolved basename is not in
    ``APPROVED_ENV_TEMPLATES``. Never infers safety from Git tracking.
    """
    if not path:
        return False
    cleaned = path.strip().strip("'\"")
    if not cleaned:
        return False
    if cleaned.startswith("$HOME/"):
        cleaned = HOME + cleaned[5:]
    elif cleaned == "$HOME":
        cleaned = HOME
    expanded = os.path.expanduser(cleaned)
    base_dir = cwd or os.getcwd()
    joined = expanded if os.path.isabs(expanded) else os.path.join(base_dir, expanded)
    norm = os.path.normpath(joined)

    if os.path.basename(norm).lower() not in APPROVED_ENV_TEMPLATES:
        return False

    try:
        lst = os.lstat(norm)
    except OSError:
        return False
    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
        return False

    try:
        real = os.path.realpath(norm)
        rst = os.stat(real)
    except OSError:
        return False
    if not stat.S_ISREG(rst.st_mode):
        return False
    if os.path.basename(real).lower() not in APPROVED_ENV_TEMPLATES:
        return False

    real_base = os.path.realpath(base_dir)
    if not os.path.isabs(expanded):
        cur = real_base
        for part in os.path.normpath(expanded).split(os.sep):
            if not part or part == ".":
                continue
            cur = os.path.join(cur, part)
            if os.path.islink(cur):
                return False
    else:
        checked_root = False
        for root_cand in (os.path.normpath(base_dir), real_base):
            if norm.startswith(root_cand + os.sep):
                cur = root_cand
                for part in norm[len(root_cand) + 1 :].split(os.sep):
                    if not part or part == ".":
                        continue
                    cur = os.path.join(cur, part)
                    if os.path.islink(cur):
                        return False
                checked_root = True
                break
        if not checked_root:
            parent_norm = os.path.normpath(os.path.dirname(norm))
            parent_real = os.path.realpath(parent_norm)
            if parent_real != parent_norm and parent_real != "/private" + parent_norm:
                return False

    return True


def is_tracked_env(path: str, cwd: str | None = None) -> bool:
    """Backward-compatible alias: returns True only for verified regular approved templates."""
    return is_approved_env_template(path, cwd=cwd)


def slipway_dir() -> str:
    return os.environ.get("SLIPWAY_GUARD_SLIPWAY_DIR") or os.path.join(HOME, ".slipway")  # override: tests only


PROTECTED_EDIT_PATHS = (
    re.compile(r"(^|/)\.github/", re.IGNORECASE),
    re.compile(r"(^|/)\.aws/", re.IGNORECASE),
    re.compile(r"(^|/)\.claude/settings(\.local)?\.json$", re.IGNORECASE),
    re.compile(r"^" + re.escape(HOME) + r"/\.claude/hooks/", re.IGNORECASE),
    re.compile(r"^" + re.escape(REPO_ROOT) + r"/(hooks|settings)/", re.IGNORECASE),
    re.compile(r"(^|/)skills/slipway/settings/", re.IGNORECASE),
    re.compile(r"^" + re.escape(CONFIG_FILE) + r"$", re.IGNORECASE),
    re.compile(r"(^|/)\.cursor/(hooks\.json|hooks/|sandbox\.json|cli-config\.json|cli\.json)", re.IGNORECASE),
)
HUMAN_ONLY = re.compile(
    _k(
        r"(^|/)\.slipway/(((PROJ|SBX)-\d+/(approvals\.json|override\.json|run\.lock|STOP|sessions\.json"
        r"|waiting\.json|transcripts(/|\b)"
        r"|review/(?![^\s'\"/]*\.replies\.json)[^\s'\"/]+\.json|review/attachments(/|\b)))"
        r"|coordinator/allow-always\.json|STOP(?=$|[\s'\"/;|&]))"
    ),
    re.IGNORECASE,
)
UI_TOKEN = re.compile(r"\.ui-token|\.slipway/\.[^\s/'\"]*[*?\[]|\.slipway/\*", re.IGNORECASE)
SLIPWAY_ROOT = os.path.join(HOME, ".slipway")
TOKEN_ANCESTORS = {SLIPWAY_ROOT, os.path.realpath(SLIPWAY_ROOT), HOME, os.path.realpath(HOME), os.path.dirname(HOME), "/"}
RECURSIVE_READ = re.compile(
    r"\b(grep|egrep|rg|ag|ack|find|tar|zip|cp|rsync)\b[^|;&]*?\s(-[a-zA-Z]*[rRa][a-zA-Z]*\s+[^|;&]*)?"
    r"(~|\$HOME|" + re.escape(HOME) + r")(/\.slipway)?/?(\s|$)",
    re.IGNORECASE,
)
SLIPWAY_UI_WRITE_API = re.compile(
    r"(127\.0\.0\.1|localhost)(:\d+)?/+api/"
    r"(gate|comment|kill-switch|run|runtime|models|answer|open|my-tickets|attach|terms?|lock-takeover|override)",
    re.IGNORECASE,
)
# redirects that write nothing anyone cares about (stderr into stdout, output thrown away)
HARMLESS_REDIRECT = re.compile(r"\d*>&\d+|&>\s*/dev/null|\d*>>?\s*/dev/null")
SANDBOX_KEY = re.compile(r"\bSBX-\d+\b")
SANDBOX_SBX_DIR = re.compile(r"^" + re.escape(HOME) + r"/\.slipway/SBX-\d+(/|$)")
SANDBOX_TMP_DIR = re.compile(r"^(/tmp/|/private/tmp/)")
SANDBOX_ALLOWED_WRITE = re.compile(r"^(" + re.escape(HOME) + r"/\.slipway/SBX-\d+(/|$)|/tmp/|/private/tmp/)")


def is_sandbox_allowed_write(path: str) -> bool:
    """True only for ~/.slipway/SBX-<n>/ or /tmp/ outside HOME (handles temp HOME under /tmp on Linux)."""
    if SANDBOX_SBX_DIR.match(path):
        return True
    if path == HOME or path.startswith(HOME + "/"):
        return False
    return bool(SANDBOX_TMP_DIR.match(path))
GIT_READ = {"status", "log", "diff", "show", "rev-parse", "ls-files", "grep", "blame", "branch --show-current",
            "describe", "cat-file", "rev-list", "merge-base", "ls-tree", "shortlog"}
# state.json and log.md of a ticket are written only through `slipway state` (or legacy slipway-state.sh): atomic, checked;
# the human-only files above are written only by the user in Slipway. Reads are fine.
STATE_FILES = re.compile(_k(r"(^|/)\.slipway/(PROJ|SBX)-\d+/(state\.json|log\.md)(?![\w.-])"), re.IGNORECASE)
OWNED_FILES = re.compile(
    _k(
        r"(^|/)\.slipway/(PROJ|SBX)-\d+/"
        r"(state\.json|log\.md|approvals\.json|override\.json|run\.lock|STOP|sessions\.json|waiting\.json)(?![\w.-])"
    ),
    re.IGNORECASE,
)
BARE_FILES = re.compile(
    r"(?<![\w./-])(state\.json|log\.md|approvals\.json|override\.json|run\.lock|STOP|sessions\.json|waiting\.json)(?![\w.-])",
    re.IGNORECASE,
)
TICKET_DIR = re.compile(_k(r"(^|/)\.slipway/(PROJ|SBX)-\d+/?$"), re.IGNORECASE)
STATE_MSG = "state.json and log.md are written through slipway state (set / log), never by hand"
# commands that only read: naming a protected file is fine for them (a redirect or tee is checked separately)
PURE_READ = {"cat", "head", "tail", "grep", "egrep", "rg", "wc", "ls", "stat", "cut", "sort", "uniq", "diff", "jq",
             "test", "[", "date", "echo", "printf", "less", "more", "file", "tr", "basename", "dirname", "realpath", "sed"}
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PREFIX_WORDS = {
    "command": set(), "exec": set(), "nohup": set(), "time": set(), "builtin": set(), "env": {"-u", "-C", "-S"},
    "nice": {"-n"}, "xargs": {"-I", "-n", "-P", "-L", "-d", "-E", "-s"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--exec-path"}
GIT_FLAG_OPTS = {"--no-pager", "--paginate", "-p", "-P", "--no-replace-objects", "--bare", "--literal-pathspecs",
                 "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs", "--no-optional-locks", "--no-advice"}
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
BASH_WRITE = re.compile(
    r"(>>?|\bsed\b[^\n|;&]*\s-i|\btee\b|\bmv\b|\bcp\b|\brm\b|\bchmod\b|\bln\b|\btruncate\b"
    r"|\bdd\b|\binstall\b|\brsync\b|\bsort\b[^\n|;&]*\s-o|\b(?:python3?|node|perl|ruby)\b)"
)
BASH_GUARDED = re.compile(
    r"\.claude/(settings(\.local)?\.json|hooks/)|(^|[\s/'\"])\.(github|aws)/"
    r"|" + re.escape(REPO_NAME) + r"/(hooks|settings)/|skills/slipway/settings/"
    r"|\.claude/slipway\.json"
    r"|\.cursor/(hooks\.json|hooks/|sandbox\.json|cli-config\.json|cli\.json)",
    re.IGNORECASE,
)
INTERPRETERS = {"python", "python3", "node", "perl", "ruby", "sh", "bash", "zsh"}
FILE_WRITERS = {"cp", "mv", "ln", "touch", "mkdir", "rm", "truncate", "chmod", "tee", "install", "rsync"}
SYSTEM_PATH = re.compile(r"^/(usr|bin|sbin|dev|System|Library|opt/homebrew)(/|$)")
