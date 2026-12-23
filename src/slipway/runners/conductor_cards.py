"""Approval card building, persistence (`waiting.json`), Cursor resume, and answering helpers."""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable, Iterable
from typing import Any

from slipway import SlipwayError
from slipway.keys import is_valid_key
from slipway.runners import cursor as cursor_runner
from slipway.runners.conductor_models import (
    PendingPrompt,
    RunRecord,
    _clear_waiting,
    _describe_tool,
    _dir_of,
    _extract_allow_rules,
    _remember_claude,
    _session_permissions,
    _waiting_file,
    is_stopped,
    log_line,
)
from slipway.state import utc_now


def build_card(
    run: RunRecord,
    tool_name: str,
    tool_input: dict[str, Any],
    suggestions: Iterable[Any] | None = None,
) -> dict[str, Any]:
    card_id = f"q{secrets.token_hex(5)}"
    if tool_name == "AskUserQuestion":
        questions = [
            {
                "question": str(q.get("question", "")),
                "header": str(q.get("header") or ""),
                "multiSelect": bool(q.get("multiSelect")),
                "options": [
                    {"label": str(o.get("label", "")), "description": str(o.get("description") or "")}
                    for o in (q.get("options") or [])
                    if isinstance(o, dict)
                ],
            }
            for q in (tool_input.get("questions") or [])
            if isinstance(q, dict)
        ]
        return {"id": card_id, "kind": "question", "toolName": tool_name, "at": utc_now(), "questions": questions}
    if tool_name == "ExitPlanMode":
        return {"id": card_id, "kind": "plan", "toolName": tool_name, "at": utc_now(), "text": str(tool_input.get("plan") or "")[:20000]}
    desc = _describe_tool(tool_name, tool_input, run.cwd)
    rules = _extract_allow_rules(suggestions)
    out: dict[str, Any] = {
        "id": card_id,
        "kind": "permission",
        "toolName": tool_name,
        "at": utc_now(),
        "verb": desc["verb"],
        "summary": desc["summary"],
        "detail": desc["detail"][:4000],
    }
    if rules:
        out["always"] = True
        out["rules"] = rules
    return out


def load_waiting(
    runs: dict[str, RunRecord],
    key: str,
    continue_cb: Callable[[RunRecord, dict[str, Any], dict[str, Any]], None],
) -> RunRecord | None:
    if key in runs or not is_valid_key(key) or is_stopped(key):
        return runs.get(key)
    try:
        w = json.loads(_waiting_file(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(w, dict):
        return None
    w_card = w.get("card")
    if not (isinstance(w_card, dict) and w_card.get("id") and w.get("input") and w.get("sessionId")):
        return None
    run = RunRecord(
        id=str(w.get("id") or f"r{secrets.token_hex(4)}"),
        key=key,
        sub=str(w.get("sub") or ""),
        prompt=str(w.get("prompt") or f"/slipway {key}"),
        cwd=str(w.get("cwd") or ""),
        runtime="cursor",
        status="waiting",
        started_at=str(w.get("startedAt") or utc_now()),
        ended_at=str(w.get("endedAt") or utc_now()),
        session_id=str(w["sessionId"]),
        reason=str(w.get("reason") or "waiting for your answer"),
        waiting=True,
    )
    raw_input = w["input"]
    run.pending[str(w_card["id"])] = PendingPrompt(
        card=w_card,
        tool_input=raw_input,
        resolver=lambda decision: continue_cb(run, raw_input, decision),
    )
    runs[key] = run
    return run


def create_cursor_card(
    run: RunRecord,
    msg: dict[str, Any],
    *,
    emit: Callable[..., None],
    continue_cb: Callable[[RunRecord, dict[str, Any], dict[str, Any]], None],
    on_event: Callable[[dict[str, Any]], Any] | None = None,
) -> None:
    card_id = f"q{secrets.token_hex(5)}"
    if msg.get("type") == "ask":
        c: dict[str, Any] = {
            "id": card_id,
            "kind": "question",
            "toolName": "AskQuestion",
            "at": utc_now(),
            "questions": msg.get("questions") or [],
        }
    else:
        verb = str(msg.get("verb") or "Run")
        perms = msg.get("permissions") or []
        c = {
            "id": card_id,
            "kind": "permission",
            "toolName": "Write" if verb == "Write" else "Shell",
            "at": utc_now(),
            "verb": verb,
            "summary": str(msg.get("what") or "")[:300],
            "detail": "\n".join(str(p) for p in perms)[:4000],
            "always": True,
        }
    run.waiting = True
    run.pending[card_id] = PendingPrompt(
        card=c, tool_input=msg, resolver=lambda decision: continue_cb(run, msg, decision)
    )
    try:
        d = _dir_of(run.key)
        d.mkdir(parents=True, exist_ok=True)
        payload = {
            "id": run.id, "key": run.key, "sub": run.sub, "prompt": run.prompt, "cwd": run.cwd,
            "startedAt": run.started_at, "endedAt": utc_now(), "sessionId": run.session_id,
            "reason": run.reason, "card": c, "input": msg,
        }
        _waiting_file(run.key).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    emit("card_created", run.key, run, extra={"card": c}, one_shot=on_event)


def continue_cursor(
    run: RunRecord,
    msg: dict[str, Any],
    decision: dict[str, Any],
    start_fn: Callable[..., dict[str, Any]],
) -> None:
    _clear_waiting(run.key)
    once: list[str] = []
    if msg.get("type") == "ask":
        answers = (decision.get("updatedInput") or {}).get("answers") or {}
        lines = "\n".join(f"- {q}: {a}" for q, a in answers.items())
        follow_up = (
            "Slipway: your AskQuestion was reported as skipped, but the user answered it in Slipway:\n"
            f"{lines}\nContinue from where you were."
        )
    elif decision.get("behavior") == "allow":
        once = [str(p) for p in (msg.get("permissions") or [])]
        if decision.get("always"):
            cursor_runner.allow_always(once)
        scope = "from now on" if decision.get("always") else "for this run"
        follow_up = (
            f"Slipway: the user allowed {scope}: {msg.get('what', '')}\n"
            "Run it again and continue from where you were."
        )
    else:
        follow_up = (
            f"Slipway: the user denied: {msg.get('what', '')}\n"
            f"Reason: {decision.get('message') or 'none given'}\n"
            "Continue without it, or stop and report why you can't."
        )
    run.waiting = False

    def _kickoff() -> None:
        try:
            start_fn(
                run.key, run.sub, cwd=run.cwd, resume=run.session_id,
                follow_up=follow_up, once=once, reason="after your answer in Slipway",
            )
        except Exception as exc:  # noqa: BLE001
            log_line(run.key, f"could not continue: {exc}")

    try:
        asyncio.get_running_loop().call_soon(_kickoff)
    except RuntimeError:
        _kickoff()


def answer_card(
    runs: dict[str, RunRecord],
    load_waiting_fn: Callable[[str], RunRecord | None],
    key: str,
    card_id: str,
    body: dict[str, Any] | None,
    emit: Callable[..., None],
) -> dict[str, bool]:
    payload = body or {}
    run = runs.get(key) or load_waiting_fn(key)
    pending = run.pending.get(card_id) if run is not None else None
    if run is None or pending is None:
        raise SlipwayError("that question was already answered or the run ended", code=404)

    answers: dict[str, str] = {}
    if pending.card["kind"] == "question":
        ans_dict = payload.get("answers") if isinstance(payload.get("answers"), dict) else {}
        for q in pending.card.get("questions") or []:
            q_text = q["question"]
            val = ans_dict.get(q_text)
            if (
                val is None
                or (isinstance(val, list) and len(val) == 0)
                or (not isinstance(val, list) and not str(val).strip())
            ):
                raise SlipwayError(f'Answer "{q_text}" first.', code=400)
            answers[q_text] = ", ".join(str(v) for v in val) if isinstance(val, list) else str(val)[:2000]

    run.pending.pop(card_id, None)
    if pending.card["kind"] == "question":
        pending.resolver({"behavior": "allow", "updatedInput": {**pending.tool_input, "answers": answers}})
        log_msg = "answered a question"
    elif payload.get("allow") is True:
        always = bool(pending.card.get("always")) and payload.get("always") is True
        if always and pending.suggestions:
            _remember_claude(list(pending.card.get("rules") or []))
        decision: dict[str, Any] = {"behavior": "allow", "updatedInput": pending.tool_input, "always": always}
        if always and pending.suggestions:
            decision["updatedPermissions"] = _session_permissions(pending.suggestions)
        pending.resolver(decision)
        log_msg = f"allowed {pending.card['toolName']}{' from now on' if always else ''}"
    else:
        pending.resolver({"behavior": "deny", "message": str(payload.get("message") or "Denied by you in Slipway.")[:500]})
        log_msg = f"denied {pending.card['toolName']}"

    log_line(key, f"{log_msg} in Slipway")
    emit("card_answered", key, run, extra={"cardId": card_id})
    return {"ok": True}
