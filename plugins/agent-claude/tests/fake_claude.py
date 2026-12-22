#!/usr/bin/env python3
"""Stands in for the claude CLI: checks how it's called, then behaves as the prompt says."""

import json
import os
import sys
import time
from pathlib import Path

args = dict(a.split("=", 1) if "=" in a else (a, "") for a in sys.argv[1:])
prompt = sys.stdin.read()
for flag in ("-p", "--verbose"):
    assert flag in args, flag
assert os.environ["CLAUDE_CONFIG_DIR"]
assert args["--permission-mode"] == "dontAsk"
assert args["--tools"] == args["--allowedTools"]
json.loads(args["--json-schema"])
token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ["ANTHROPIC_API_KEY"]


def result(**extra):
    base = {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.01}
    usage = {"input_tokens": 1, "cache_read_input_tokens": 9, "output_tokens": 5}
    models = {args["--model"]: {"costUSD": 0.009}, "small": {"costUSD": 0.001}}
    print(json.dumps({**base, "usage": usage, "modelUsage": models, **extra}))


print(json.dumps({"type": "system", "subtype": "init", "args": args, "env": sorted(os.environ)}))
if "SLEEP" in prompt:
    sys.stdout.flush()
    time.sleep(30)
elif "CRASH" in prompt:
    sys.exit(f"something broke with {token}")
elif "BUDGET" in prompt:
    result(is_error=True, subtype="error_max_budget_usd", errors=["Reached maximum budget"])
elif "AUTH" in prompt:
    result(is_error=True, result="Failed to authenticate. API Error: 401")
elif "REFUSE" in prompt:
    result(result="I'd rather not.")
elif "LEAK" in prompt:
    result(structured_output={"answer": f"the token is {token}"})
else:
    app = Path("app.py")
    if "Edit" in args["--tools"].split(",") and app.exists():
        app.write_text(app.read_text().replace("a - b", "a + b"))
    result(structured_output={"answer": "minus"})
