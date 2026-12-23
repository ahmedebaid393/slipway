"""Interactive/non-interactive chat source setup for `slipway install` and `slipway chats`.

Replaces dashboard/chats/setup.mjs.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

from slipway.chats.index import detected, refresh_sync, sources
from slipway.config import config_path, raw_config
from slipway.state import update_json


def setup_chats(
    *,
    ask: bool = False,
    prompt_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Configure `chats.sources` in ~/.claude/slipway.json and build the initial chat index."""
    cfg_file = config_path()
    if not cfg_file.is_file():
        return {"skipped": True, "reason": "no ~/.claude/slipway.json yet", "sources": [], "indexed": 0}

    cfg = raw_config()
    found = detected()
    ready = [a for a in found if a.get("adapter")]
    later = [a for a in found if not a.get("adapter")]

    if not ready:
        return {
            "skipped": True,
            "reason": "no agent with chats found on this Mac",
            "sources": [],
            "unsupported": [a["name"] for a in later],
            "indexed": 0,
        }

    chats_cfg = cfg.get("chats") if isinstance(cfg.get("chats"), dict) else {}
    chosen = chats_cfg.get("sources")
    should_ask = ask or not isinstance(chosen, list)

    if should_ask:
        interactive = prompt_fn is not None or sys.stdin.isatty()
        asker = prompt_fn or input
        selected: list[str] = []
        for agent in ready:
            if interactive:
                try:
                    ans = asker(f"    {agent['name']}? [Y/n] ").strip().lower()
                except EOFError:
                    ans = "y"
            else:
                ans = "y"
            if not ans or ans.startswith("y"):
                selected.append(str(agent["id"]))

        def _update(cur: Any) -> dict[str, Any]:
            base = cur if isinstance(cur, dict) else {}
            chats_section = dict(base.get("chats") or {}) if isinstance(base.get("chats"), dict) else {}
            chats_section["sources"] = selected
            base["chats"] = chats_section
            return base

        update_json(cfg_file, _update)
        chosen_ids = selected
    else:
        chosen_ids = [str(a["id"]) for a in sources()]

    state = refresh_sync()
    groups = state.get("groups") or {}
    total_indexed = sum(len(g.get("items") or []) for g in groups.values() if isinstance(g, dict))
    has_errors = any(bool(g.get("error")) for g in groups.values() if isinstance(g, dict))

    return {
        "skipped": False,
        "sources": chosen_ids,
        "sourceNames": [a["name"] for a in ready if a["id"] in chosen_ids],
        "unsupported": [a["name"] for a in later],
        "indexed": total_indexed,
        "hasErrors": has_errors,
    }


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    ask = "--ask" in args
    result = setup_chats(ask=ask)
    if result.get("skipped"):
        print(f"  skipped: {result.get('reason')}")
        return 0
    names = ", ".join(result.get("sourceNames") or []) or "none"
    print(f"  listing chats from: {names}")
    if result.get("unsupported"):
        print(f"  found but not supported yet: {', '.join(result['unsupported'])}")
    err_note = " (some sources could not be read; Slipway shows which)" if result.get("hasErrors") else ""
    print(f"  indexed {result['indexed']} chats{err_note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
