"""Line and intra-line word LCS diff for versioned review documents."""

from __future__ import annotations

import re
from typing import Any

_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")


def _lcs(a: list[str], b: list[str]) -> list[tuple[str, str]]:
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row = dp[i]
        next_row = dp[i + 1]
        ai = a[i]
        for j in range(m - 1, -1, -1):
            if ai == b[j]:
                row[j] = next_row[j + 1] + 1
            else:
                row[j] = max(next_row[j], row[j + 1])

    ops: list[tuple[str, str]] = []
    i = j = 0
    while i < n and j < m:
        if a[i] == b[j]:
            ops.append(("eq", a[i]))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            ops.append(("del", a[i]))
            i += 1
        else:
            ops.append(("add", b[j]))
            j += 1
    while i < n:
        ops.append(("del", a[i]))
        i += 1
    while j < m:
        ops.append(("add", b[j]))
        j += 1
    return ops


def diff_text(a_text: str, b_text: str) -> list[dict[str, Any]]:
    """Compute line-by-line LCS diff with intra-line word highlights."""
    a = _HTML_COMMENT_RE.sub("", a_text).split("\n")
    b = _HTML_COMMENT_RE.sub("", b_text).split("\n")
    if len(a) * len(b) > 4_000_000:
        return [{"op": "del", "text": a_text}, {"op": "add", "text": b_text}]
    ops: list[dict[str, Any]] = [{"op": op, "text": txt} for op, txt in _lcs(a, b)]
    k = 0
    while k < len(ops) - 1:
        cur, nxt = ops[k], ops[k + 1]
        if (
            cur["op"] == "del"
            and nxt["op"] == "add"
            and cur["text"].strip()
            and nxt["text"].strip()
        ):
            wa = re.split(r"(\s+)", cur["text"])
            wb = re.split(r"(\s+)", nxt["text"])
            if len(wa) * len(wb) < 250_000:
                w_ops = _lcs(wa, wb)
                cur["words"] = [[o == "del", t] for o, t in w_ops if o != "add"]
                nxt["words"] = [[o == "add", t] for o, t in w_ops if o != "del"]
            k += 2
            continue
        k += 1
    return ops
