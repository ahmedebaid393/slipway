"""Pull-request attention item generation for ticket triage."""

from __future__ import annotations

from typing import Any


def _pr_items(t: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    mt = t.get("mergeTarget") or "main"
    need_approval = t.get("requireApproval") is not False
    watch = t.get("watch")
    watching = bool(isinstance(watch, dict) and watch.get("cron"))
    fresh_threads: list[tuple[int, dict[str, Any]]] = []
    answered_threads: list[tuple[int, dict[str, Any]]] = []

    work = t.get("work") if isinstance(t.get("work"), dict) else {}
    for repo, w in work.items():
        if not isinstance(w, dict):
            continue
        prs = w.get("prs") or []
        for p in prs:
            if not isinstance(p, dict):
                continue
            if not p.get("state") or p.get("loading") or p.get("error"):
                continue
            name = f"PR #{p.get('number')} ({repo} → {p.get('base')})"
            state = p.get("state")
            base = p.get("base")
            url = p.get("url")
            if state == "MERGED":
                if base == mt:
                    items.append({"level": "done", "title": f"{name} is merged", "url": url})
                continue
            if state == "CLOSED":
                items.append({"level": "warn", "title": f"{name} was closed without merging", "url": url})
                continue

            checks = p.get("checks") or {"failed": 0, "pending": 0, "failing": []}
            failed = int(checks.get("failed") or 0)
            pending = int(checks.get("pending") or 0)
            failing_names = checks.get("failing") or []

            if failed:
                item: dict[str, Any] = {
                    "level": "warn",
                    "title": f"{failed} check{'s' if failed > 1 else ''} failing on {name}",
                    "detail": ", ".join(str(x) for x in failing_names),
                    "url": url,
                    "command": f"/slipway {t['key']} watch" if (base == mt and not watching) else None,
                    "hint": (
                        "Look at the check on GitHub; it may be a known flaky or quality-gate check."
                        if base != mt
                        else "The PR watch handles it on its next tick."
                        if watching
                        else f"The PR watch fixes failing checks on the PR to {mt} automatically."
                    ),
                }
                if base == mt and not watching:
                    item["run"] = "watch"
                items.append(item)

            if p.get("mergeable") == "CONFLICTING":
                if base == mt:
                    c_item: dict[str, Any] = {
                        "level": "warn",
                        "title": f"{name} conflicts with {mt}",
                        "url": url,
                        "command": None if watching else f"/slipway {t['key']} watch",
                        "hint": (
                            f"The PR watch merges {mt} into the branch on its next tick (never a rebase)."
                            if watching
                            else f"The PR watch merges {mt} into the branch and resolves it (never a rebase)."
                        ),
                    }
                    if not watching:
                        c_item["run"] = "watch"
                    items.append(c_item)
                else:
                    items.append(
                        {
                            "level": "you",
                            "title": f"{name} conflicts with {base}",
                            "url": url,
                            "hint": f"The agents never merge {base} into the ticket branch. Resolve it on GitHub as you do today.",
                        }
                    )

            open_th = int(p.get("openThreads") or 0)
            ans_th = int(p.get("answeredThreads") or 0)
            if open_th - ans_th > 0:
                fresh_threads.append((open_th - ans_th, p))
            if ans_th > 0:
                answered_threads.append((ans_th, p))

            if p.get("reviewDecision") == "CHANGES_REQUESTED":
                items.append(
                    {
                        "level": "you",
                        "title": f"Changes requested on {name}",
                        "url": url,
                        "command": f"/slipway {t['key']} fix-review",
                        "run": "fix-review",
                    }
                )

            if base == mt:
                green = not failed and not pending
                decision = p.get("reviewDecision")
                approved = (decision == "APPROVED") if need_approval else (decision != "CHANGES_REQUESTED")
                if approved and green and not open_th and p.get("mergeable") == "MERGEABLE":
                    others = [
                        str(x.get("base"))
                        for x in prs
                        if isinstance(x, dict) and x.get("base") != mt and x.get("state") == "OPEN"
                    ]
                    m_item: dict[str, Any] = {
                        "level": "you",
                        "title": f"{name} is {'approved and ' if need_approval else ''}green: ready to merge",
                        "url": url,
                        "command": f"/slipway {t['key']} merge",
                        "run": "merge",
                    }
                    if others:
                        m_item["hint"] = f"Merge the PRs to {', '.join(others)} first."
                    items.append(m_item)
                elif need_approval and (decision == "REVIEW_REQUIRED" or not decision):
                    items.append(
                        {"level": "others", "title": f"Waiting for a teammate to review {name}", "url": url}
                    )
                if pending:
                    items.append(
                        {
                            "level": "others",
                            "title": f"{pending} check{'s' if pending > 1 else ''} still running on {name}",
                            "url": url,
                        }
                    )

    if fresh_threads:
        total_n = sum(n for n, _ in fresh_threads)
        pr_nums = ", ".join(f"#{p.get('number')}" for _, p in fresh_threads)
        items.append(
            {
                "level": "you",
                "title": f"{total_n} new review thread{'s' if total_n > 1 else ''} on {pr_nums}",
                "url": fresh_threads[0][1].get("url"),
                "command": f"/slipway {t['key']} fix-review",
                "run": "fix-review",
                "hint": "The agent fixes or answers each thread; you resolve them.",
            }
        )
    if answered_threads:
        total_n = sum(n for n, _ in answered_threads)
        pr_nums = ", ".join(f"#{p.get('number')}" for _, p in answered_threads)
        items.append(
            {
                "level": "you",
                "title": (
                    f"{total_n} review thread{'s' if total_n > 1 else ''} answered by the agent "
                    f"on {pr_nums}: resolve {'them' if total_n > 1 else 'it'} on GitHub"
                ),
                "url": answered_threads[0][1].get("url"),
                "hint": (
                    "Read the agent's reply (fixed, or declined with a reason). "
                    "Agree: resolve the thread. Disagree: reply on GitHub, and it comes back here to fix."
                ),
            }
        )
    return items
