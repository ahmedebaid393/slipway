"""Shell command splitting, wrapper stripping, and write-target extraction."""
from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator

from .config import ENV_ASSIGN, HARMLESS_REDIRECT, HOME, PREFIX_WORDS, SHELLS


def split_commands(text: str) -> list[str]:
    """Split a command line on && || ; | and newlines, but not inside quotes (so `bash -c 'cd x && git push'` stays one
    command), and treat a heredoc body as its own lines. With an unbalanced quote it falls back to splitting
    everywhere, which can only make the policy checks stricter."""
    parts: list[str] = []
    buf: list[str] = []
    heredocs: list[str] = []
    q = None
    i, n = 0, len(text)

    def flush() -> None:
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


def drop_prefix(args: list[str]) -> list[str]:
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


def is_shell_c(args: list[str]) -> bool:
    return os.path.basename(args[0]) in SHELLS and any(
        a.startswith("-") and not a.startswith("--") and "c" in a[1:] for a in args[1:]
    )


def _extract_substitutions(text: str) -> list[str]:
    """Extract inner commands from $(...) and backticks `...` outside single quotes."""
    subs: list[str] = []
    q: str | None = None
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if q == "'":
            if c == "'":
                q = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        if c == "'" and q is None:
            q = "'"
            i += 1
            continue
        if c == '"':
            q = None if q == '"' else '"'
            i += 1
            continue
        if c == "`":
            j = i + 1
            while j < n and text[j] != "`":
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                else:
                    j += 1
            if j < n:
                inner = text[i + 1 : j].strip()
                if inner:
                    subs.append(inner)
                i = j + 1
                continue
        if c == "$" and i + 1 < n and text[i + 1] == "(":
            depth_p = 1
            j = i + 2
            while j < n and depth_p > 0:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == "(":
                    depth_p += 1
                elif text[j] == ")":
                    depth_p -= 1
                j += 1
            inner = text[i + 2 : j - 1 if depth_p == 0 else j].strip()
            if inner:
                subs.append(inner)
            i = j
            continue
        i += 1
    return subs


def segments(command: str, depth: int = 0) -> Iterator[list[str]]:
    """Split a shell command line into simple commands (good enough for policy checks). Wrappers are looked through,
    command substitutions ($(...) / `...`) and `bash -c` / `eval` yield inner commands before the outer command."""
    for part in split_commands(command):
        if depth < 4:
            for sub in _extract_substitutions(part):
                yield from segments(sub, depth + 1)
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


def resolve_path(workdir: str, tok: str) -> str:
    return os.path.abspath(os.path.join(workdir, os.path.expanduser(tok.strip("'\"").replace("$HOME", HOME))))


def write_targets(args: list[str], workdir: str) -> list[str]:
    """The paths one simple command writes: redirect targets, the operands of tee/mv/rm/touch/..., the last operand of
    cp/ln/install/rsync, and the files of sed -i."""
    prog = os.path.basename(args[0])
    text = HARMLESS_REDIRECT.sub(" ", " ".join(args))
    targets = [resolve_path(workdir, t) for t in re.findall(r"(?<![<\d])>>?\s*([^\s|;&<>]+)", text)]
    ops = [a for a in args[1:] if not a.startswith("-")]
    if prog in ("cp", "install", "rsync", "ln"):
        targets += [resolve_path(workdir, ops[-1])] if ops else []
    elif prog in ("mv", "rm", "tee", "truncate", "chmod", "touch"):
        targets += [resolve_path(workdir, a) for a in ops]
    elif prog == "sed" and any(a.startswith("-i") for a in args[1:]):
        targets += [resolve_path(workdir, a) for a in ops[1:]]
    return targets
