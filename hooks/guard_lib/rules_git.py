"""Git and GitHub CLI rules for slipway-guard."""
from __future__ import annotations

import os
import re
import subprocess

from .config import (
    GIT_FLAG_OPTS,
    GIT_VALUE_OPTS,
    PROJECT,
    PROTECTED_BRANCHES,
    SLIPWAY_BRANCH,
)
from .output import decide, escalate, in_slipway


def git_branch(directory: str) -> str:
    try:
        out = subprocess.run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"],
                             capture_output=True, text=True, timeout=5, check=False)
        return out.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def git_strip(args: list[str], workdir: str) -> tuple[str, list[str]]:
    """Drop git's global options (-C <dir>, -C<dir>, -c k=v, -ck=v, --git-dir, --work-tree, --no-pager, ...)."""
    i = 1
    while i < len(args):
        a = args[i]
        if a in GIT_VALUE_OPTS and i + 1 < len(args):
            if a in ("-C", "--work-tree"):
                workdir = os.path.join(workdir, os.path.expanduser(args[i + 1]))
            i += 2
        elif a.startswith("-C") and len(a) > 2:
            workdir = os.path.join(workdir, os.path.expanduser(a[2:]))
            i += 1
        elif a.startswith("-c") and len(a) > 2 and "=" in a:
            i += 1
        elif "=" in a and a.split("=", 1)[0] in GIT_VALUE_OPTS:
            if a.startswith("--work-tree="):
                workdir = os.path.join(workdir, os.path.expanduser(a.split("=", 1)[1]))
            i += 1
        elif a in GIT_FLAG_OPTS:
            i += 1
        else:
            break
    return workdir, [args[0]] + args[i:]


def check_git(args: list[str], workdir: str, slipway: bool) -> None:
    raw_joined = " ".join(args)
    workdir, stripped = git_strip(args, workdir)
    slipway = slipway or in_slipway(workdir)
    if slipway and re.search(
        r"(?:^|\s)(?:-c\s*core\.hooksPath=|-c\s*alias\.|--upload-pack(?:=|\s)|--receive-pack(?:=|\s))",
        raw_joined,
        re.IGNORECASE,
    ):
        decide("deny", "overriding git hooksPath, aliases, or upload/receive-pack is not allowed in /slipway worktrees")
    args = stripped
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


def check_gh(args: list[str]) -> None:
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
        if re.search(r"/merge\b", joined) and re.search(r"-X\s*PUT|--method[=\s]+PUT", joined):
            decide("deny", "agents never merge PRs")
        if re.search(r"-X\s*DELETE|--method[=\s]+DELETE", joined):
            decide("ask", "gh api DELETE")
    if args[1:3] in (["repo", "delete"], ["release", "delete"]):
        decide("deny", "destructive gh command")
    if args[1:2] == ["issue"] and args[2:3] and args[2] not in ("view", "list", "status"):
        decide("deny", "the issue is the business ticket: agents only read it (gh issue view/list)")
