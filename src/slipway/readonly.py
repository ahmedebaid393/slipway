"""Strict allowlist classifier for read-only shell commands.

Determines whether a shell command only inspects code and ticket files (so interactive
runs can allow it without prompting). Every pipeline/compound segment must match an
explicitly safe read-only form, with zero redirections, subshells, substitutions, or
secret path references.
"""

from __future__ import annotations

import re

from slipway.config import get_config
from slipway.keys import is_valid_key, key_src

GIT_READ = frozenset(
    {
        "show",
        "grep",
        "log",
        "ls-tree",
        "ls-files",
        "diff",
        "status",
        "rev-parse",
        "cat-file",
        "blame",
    }
)
FILTERS = frozenset(
    {
        "cat",
        "ls",
        "head",
        "tail",
        "wc",
        "cut",
        "grep",
        "rg",
        "echo",
        "date",
        "sort",
        "uniq",
        "tr",
        "nl",
        "basename",
        "dirname",
    }
)
SECRET_RE = re.compile(
    r"\.ssh|\.aws|\.gnupg|\.netrc|\.npmrc|(^|/)\.env|\.ui-token|id_rsa|id_ed25519|credentials|Keychains",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r'"(?:\\.|[^"])*"|\'[^\']*\'|\S+')
_SED_PRINT_RE = re.compile(r"^(\d+(,(\d+|\$))?p;?)+$")
_GIT_DANGEROUS_OPT_RE = re.compile(r"^--output|^--ext-diff$|^--textconv$|^--open-files-in-pager|^-O")
_ASSIGN_RE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)=['\"]?([\w./-]+)['\"]?$")
_VAR_REF_RE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_IDENT_RE = re.compile(r"^[a-z_]\w*$", re.IGNORECASE)
_STDERR_DISCARD_RE = re.compile(r"\s2>(/dev/null|&1)")
_DATE_SET_RE = re.compile(r"^-[a-z]*s")
_OUTPUT_FLAG_RE = re.compile(r"^-[a-z]*o|^--output")
_RG_EXEC_FLAG_RE = re.compile(r"^--pre(?:$|=|-glob(?:$|=))")
_SORT_EXEC_FLAG_RE = re.compile(r"^--compress-program(?:$|=)")

_LOG_APPEND_MARKER = "\x00slipway_log_append"


def _split_parts(cmd: str) -> list[str] | None:
    """Split on unquoted `;`, `&&`, `||`, `|`; return None on unsupported shell syntax."""
    out: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i = 0
    n = len(cmd)
    while i < n:
        c = cmd[i]
        if quote is not None:
            if c == quote:
                quote = None
                cur.append(c)
            elif quote == '"':
                if c == "`" or (c == "$" and i + 1 < n and cmd[i + 1] == "("):
                    return None
                if c == "\\":
                    cur.append(c)
                    i += 1
                    if i < n:
                        cur.append(cmd[i])
                else:
                    cur.append(c)
            else:
                cur.append(c)
            i += 1
            continue

        if c in ("'", '"'):
            quote = c
            cur.append(c)
            i += 1
            continue

        if c == "\\":
            cur.append(c)
            i += 1
            if i < n:
                cur.append(cmd[i])
            i += 1
            continue

        if c == ";" or c == "|" or (c == "&" and i + 1 < n and cmd[i + 1] == "&"):
            if c != ";" and i + 1 < n and cmd[i + 1] == c:
                i += 1
            out.append("".join(cur).strip())
            cur = []
            i += 1
            continue

        if c in ("&", ">", "<", "`", "(", ")", "\n"):
            return None
        if c == "$" and i + 1 < n and cmd[i + 1] == "(":
            return None

        cur.append(c)
        i += 1

    if quote is not None:
        return None
    out.append("".join(cur).strip())
    return [p for p in out if p]


def _unquote_word(tok: str) -> str:
    """Strip inline quotes and backslash escapes so partial quoting cannot hide secret paths."""
    out: list[str] = []
    q: str | None = None
    i = 0
    n = len(tok)
    while i < n:
        c = tok[i]
        if q is not None:
            if c == q:
                q = None
            elif c == "\\" and q == '"' and i + 1 < n:
                i += 1
                out.append(tok[i])
            else:
                out.append(c)
        elif c in ("'", '"'):
            q = c
        elif c == "\\" and i + 1 < n:
            i += 1
            out.append(tok[i])
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _extract_words(part: str) -> list[str]:
    return [_unquote_word(tok) for tok in _WORD_RE.findall(part)]


def _unknown_var(token: str, known_vars: set[str]) -> bool:
    if "$" not in token:
        return False
    pos = 0
    while True:
        idx = token.find("$", pos)
        if idx < 0:
            return False
        m = _VAR_REF_RE.match(token, idx)
        if not m:
            return True
        name = m.group(1) or m.group(2)
        if name not in known_vars:
            return True
        pos = m.end()


def _git_ok(words: list[str], known_vars: set[str]) -> bool:
    idx = 1
    if len(words) > 1 and words[1] == "-C":
        if len(words) < 3 or not words[2]:
            return False
        if words[2].startswith("$") and words[2][1:] not in known_vars:
            return False
        idx = 3
    if idx >= len(words):
        return False
    subcmd = words[idx]
    rest = words[idx + 1 :]
    if subcmd == "fetch":
        allowed_fetch = {"-q", "--quiet", "origin", *get_config().get("targets", ["main"])}
        return all(arg in allowed_fetch for arg in rest)
    if subcmd not in GIT_READ:
        return False
    return not any(_GIT_DANGEROUS_OPT_RE.search(arg) for arg in rest)


def read_only_shell(command: str | None, key: str | None = None) -> bool:
    """Return True iff `command` is provably read-only (or appends a literal line to `key`'s log.md)."""
    cmd = _STDERR_DISCARD_RE.sub("", str(command or ""))
    if key and is_valid_key(key):
        cmd = cmd.replace(f">> ~/.slipway/{key}/log.md", _LOG_APPEND_MARKER)

    parts = _split_parts(cmd)
    if not parts:
        return False

    mkdir_re = re.compile(rf"^~/\.slipway/{key_src()}/?$")
    known_vars: set[str] = set()

    for raw_part in parts:
        part = raw_part
        if part == "done":
            continue
        if part.startswith("do "):
            part = part[3:].strip()
        words = _extract_words(part)
        if not words:
            return False

        if _LOG_APPEND_MARKER in words:
            ok_log = (
                words[0] == "echo"
                and words[-1] == _LOG_APPEND_MARKER
                and words.index(_LOG_APPEND_MARKER) == len(words) - 1
                and not any("$" in w or "`" in w for w in words)
            )
            if not ok_log:
                return False
            continue

        if any(SECRET_RE.search(w) for w in words):
            return False

        assign = _ASSIGN_RE.fullmatch(part)
        if assign:
            known_vars.add(assign.group(1))
            continue

        if (
            words[0] == "for"
            and len(words) >= 4
            and _IDENT_RE.fullmatch(words[1])
            and words[2] == "in"
            and not any("$" in w for w in words[3:])
        ):
            known_vars.add(words[1])
            continue

        if any(_unknown_var(w, known_vars) for w in words[1:]):
            return False

        cmd_name = words[0]
        if cmd_name == "git":
            if not _git_ok(words, known_vars):
                return False
            continue
        if cmd_name == "cd":
            if len(words) != 2 or words[1].startswith("$"):
                return False
            continue
        if cmd_name == "mkdir":
            if len(words) != 3 or words[1] != "-p" or not mkdir_re.fullmatch(words[2]):
                return False
            continue
        if cmd_name == "sed":
            if (
                len(words) < 3
                or words[1] != "-n"
                or not _SED_PRINT_RE.fullmatch(words[2])
                or any(w.startswith("-") for w in words[3:])
            ):
                return False
            continue
        if cmd_name == "rg" and any(_RG_EXEC_FLAG_RE.search(w) for w in words[1:]):
            return False
        if cmd_name == "sort" and any(_SORT_EXEC_FLAG_RE.search(w) for w in words[1:]):
            return False
        if cmd_name == "date" and any(_DATE_SET_RE.search(w) for w in words):
            return False
        if cmd_name in ("sort", "uniq") and any(_OUTPUT_FLAG_RE.search(w) for w in words):
            return False
        if cmd_name == "uniq" and len([w for w in words if not w.startswith("-")]) > 2:
            return False
        if cmd_name not in FILTERS:
            return False

    return True


# Alias for camelCase parity
readOnlyShell = read_only_shell
