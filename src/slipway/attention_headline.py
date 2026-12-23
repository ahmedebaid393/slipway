"""Single-sentence headline summarizer for ticket ownership."""

from __future__ import annotations

from typing import Any

from slipway import APP_NAME

STAGE_SENTENCE: dict[str, tuple[str, str]] = {
    "intake": ("agents", "Reading the ticket, its comments, linked work and the code it touches."),
    "refine": ("you", "Drafting the intent. It needs your approval (gate 1) before planning starts."),
    "plan": ("you", "Writing the implementation plan. It needs your approval (gate 2) before any code is written."),
    "implement": ("agents", "Agents are writing the code test-first in their own worktree."),
    "review": ("agents", "Independent review passes are checking the change; blocking findings go back to the implementer."),
    "pr": ("agents", "Opening the pull requests to the target branches."),
    "in-review": ("others", "Pull requests are open and waiting for review."),
    "merged": ("done", "Merged. Any deployment after it, and Done, stay with you."),
    "blocked": ("blocked", "Blocked."),
}


def headline(t: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, str]:
    """Return a single sentence summarizing who owns the next step on a ticket."""
    running = [a for a in (t.get("agents") or []) if isinstance(a, dict) and a.get("status") == "running"]
    top = next((i for i in items if i.get("level") in ("blocked", "you")), None)
    ctrl = t.get("control") if isinstance(t.get("control"), dict) else None
    run_obj = ctrl.get("run") if ctrl and isinstance(ctrl.get("run"), dict) else None

    if not top and run_obj and run_obj.get("status") == "running":
        return {"owner": "agents", "text": f"{APP_NAME} is running {run_obj.get('prompt')}."}
    if top:
        return {
            "owner": "blocked" if top["level"] == "blocked" else "you",
            "text": str(top["title"]),
        }
    if t.get("finished"):
        return {
            "owner": "done",
            "text": (
                "Sandbox finished: it ended after gate 2."
                if t.get("sandbox")
                else "Merged. Any deployment after it, and Done, are yours."
            ),
        }
    if running:
        roles = ", ".join(str(a.get("role") or "") for a in running)
        verb = "agents are" if len(running) > 1 else "agent is"
        return {"owner": "agents", "text": f"{len(running)} {verb} working: {roles}."}

    stage = str(t.get("stage") or "")
    owner, text = STAGE_SENTENCE.get(stage, ("agents", stage or "Not started."))
    others = next((i for i in items if i.get("level") == "others"), None)
    if stage == "in-review" and others:
        return {"owner": "others", "text": str(others["title"])}
    return {"owner": owner, "text": text}
