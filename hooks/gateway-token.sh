#!/bin/sh
# apiKeyHelper for an Anthropic gateway (gateway.anthropicBaseUrl in ~/.claude/slipway.json;
# `slipway install` configures ANTHROPIC_BASE_URL and this helper in ~/.claude/settings.json).
# Prints ONLY the token (Claude Code sends it as Authorization and x-api-key).
# The token lives in the macOS login Keychain (service gateway.keychainService, default
# ANTHROPIC_API_KEY; account = your macOS user), never in a file.
SERVICE=$(/usr/bin/python3 -I -c 'import json,os,re
try: s = json.load(open(os.path.expanduser("~/.claude/slipway.json"))).get("gateway", {}).get("keychainService") or ""
except Exception: s = ""
print(s if re.fullmatch(r"[\w.-]{1,64}", s) else "ANTHROPIC_API_KEY")')
exec /usr/bin/security find-generic-password -s "$SERVICE" -a "$(/usr/bin/id -un)" -w
