"""Safe Markdown parser producing structured blocks with stable FNV-1a IDs and inline tokens.

Never emits HTML: HTML comments are stripped, raw tags remain literal text, and hyperlinks
are allowed only for https://github.com/ and Jira Cloud (*.atlassian.net) URLs.
"""

from __future__ import annotations

import re
from typing import Any

LINK_OK_RE = re.compile(r"^https://(github\.com|[a-z0-9][a-z0-9-]*\.atlassian\.net)/")
_NORMALIZE_STRIP_RE = re.compile(r"[`*_[\]()>#|]")
_WHITESPACE_RE = re.compile(r"\s+")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_FENCE_RE = re.compile(r"^\s*(```|~~~)\s*([\w-]*)\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_LINE_RE = re.compile(r"^\s*\|")
_TABLE_SEP_RE = re.compile(r"^:?-{2,}:?$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_LIST_ITEM_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_CONT_LINE_RE = re.compile(r"^\s+\S")
_INDENT_RE = re.compile(r"^\s{2,}")
_INLINE_RE = re.compile(
    r"(`+)([\s\S]*?)\1"
    r"|\*\*([\s\S]+?)\*\*"
    r"|__([\s\S]+?)__"
    r"|\*([^*\s][^*]*?)\*"
    r"|(?<![\w])_([^_\s][^_]*?)_(?![\w])"
    r"|\[([^\]]+)\]\(([^)\s]+)\)"
)

_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _to_base36(num: int) -> str:
    if num == 0:
        return "0"
    chars: list[str] = []
    n = num
    while n > 0:
        n, rem = divmod(n, 36)
        chars.append(_BASE36[rem])
    return "".join(reversed(chars))


def _fnv1a_32(text: str) -> str:
    h = 0x811C9DC5
    for ch in text:
        h ^= ord(ch)
        h = (h * 0x01000193) & 0xFFFFFFFF
    return _to_base36(h)


def normalize(s: Any) -> str:
    """Normalize text for stable block-ID hashing and fuzzy comment anchoring."""
    cleaned = _NORMALIZE_STRIP_RE.sub(" ", str(s or "").lower())
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def parse_blocks(src: Any) -> list[dict[str, Any]]:
    """Parse Markdown source into structured blocks with stable content-addressed IDs."""
    cleaned = _HTML_COMMENT_RE.sub("", re.sub(r"\r\n?", "\n", str(src or "")))
    lines = cleaned.split("\n")
    blocks: list[dict[str, Any]] = []
    heading_path: list[str] = []
    para: dict[str, Any] | None = None
    item: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal para
        if para is not None:
            blocks.append(para)
            para = None

    def push(block: dict[str, Any]) -> None:
        flush()
        blocks.append(block)

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            flush()
            item = None
            i += 1
            continue

        m = _FENCE_RE.match(line)
        if m:
            fence = m.group(1)
            lang = m.group(2) or ""
            body: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith(fence):
                body.append(lines[i])
                i += 1
            push({"type": "code", "lang": lang, "text": "\n".join(body), "path": list(heading_path)})
            item = None
            i += 1
            continue

        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            heading_text = m.group(2)
            del heading_path[level - 1 :]
            push({"type": "heading", "level": level, "text": heading_text, "path": list(heading_path)})
            while len(heading_path) < level - 1:
                heading_path.append("")
            heading_path.append(heading_text)
            item = None
            i += 1
            continue

        if _RULE_RE.match(line):
            push({"type": "rule", "text": "", "path": list(heading_path)})
            item = None
            i += 1
            continue

        if _TABLE_LINE_RE.match(line):
            rows: list[list[str]] = []
            while i < n and _TABLE_LINE_RE.match(lines[i]):
                stripped = re.sub(r"^\||\|$", "", lines[i].strip())
                cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", stripped)]
                if not all(_TABLE_SEP_RE.fullmatch(c) for c in cells):
                    rows.append(cells)
                i += 1
            push(
                {
                    "type": "table",
                    "rows": rows,
                    "text": "\n".join(" | ".join(r) for r in rows),
                    "path": list(heading_path),
                }
            )
            item = None
            continue

        m = _QUOTE_RE.match(line)
        if m:
            if para is not None and para["type"] == "quote":
                para["text"] += f"\n{m.group(1)}"
            else:
                flush()
                para = {"type": "quote", "text": m.group(1), "path": list(heading_path)}
                item = None
            i += 1
            continue

        m = _LIST_ITEM_RE.match(line)
        if m:
            flush()
            indent_len = len(m.group(1).replace("\t", "    "))
            marker = m.group(2)
            item = {
                "type": "item",
                "ordered": bool(re.search(r"\d", marker)),
                "marker": marker,
                "depth": indent_len // 2,
                "text": m.group(3),
                "path": list(heading_path),
            }
            blocks.append(item)
            i += 1
            continue

        if item is not None and _CONT_LINE_RE.match(line) and para is None:
            item["text"] += f" {line.strip()}"
            i += 1
            continue

        if para is not None and para["type"] == "para":
            para["text"] += f"\n{line.strip()}"
            i += 1
            continue

        flush()
        para = {
            "type": "para",
            "text": line.strip(),
            "path": list(heading_path),
            "indent": bool(_INDENT_RE.match(line)),
        }
        i += 1

    flush()

    seen: dict[str, int] = {}
    for block in blocks:
        key = f"{'/'.join(block['path'])}|{block['type']}|{normalize(block['text'])}"
        base = f"b{_fnv1a_32(key)}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        block["id"] = base if count == 1 else f"{base}-{count}"

    return blocks


def inline(src: Any) -> list[dict[str, Any]]:
    """Tokenize inline Markdown formatting into safe structured tokens."""
    out: list[dict[str, Any]] = []
    s = str(src or "")
    last = 0
    for m in _INLINE_RE.finditer(s):
        if m.start() > last:
            out.append({"t": "text", "v": s[last : m.start()]})
        if m.group(1):
            out.append({"t": "code", "v": m.group(2)})
        elif m.group(3) or m.group(4):
            out.append({"t": "strong", "kids": inline(m.group(3) or m.group(4))})
        elif m.group(5) or m.group(6):
            out.append({"t": "em", "kids": inline(m.group(5) or m.group(6))})
        elif m.group(7):
            href = m.group(8)
            if LINK_OK_RE.match(href):
                out.append({"t": "link", "href": href, "kids": inline(m.group(7))})
            else:
                out.append({"t": "text", "v": m.group(7)})
        last = m.end()
    if last < len(s):
        out.append({"t": "text", "v": s[last:]})
    return out


def plain_text(src: Any) -> str:
    """Strip inline Markdown syntax and return plain text."""

    def _flatten(token: dict[str, Any]) -> str:
        if "kids" in token:
            return "".join(_flatten(k) for k in token["kids"])
        return str(token.get("v", ""))

    return "".join(_flatten(tok) for tok in inline(src))


# Aliases matching legacy JS exports
parseBlocks = parse_blocks
plainText = plain_text
