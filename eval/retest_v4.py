#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Retest only finish_reason=length cases at 16384 tokens."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eval_core as core
import debug_suite_v4 as suite

RUN = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "runs", "v4_20261210")
BASE = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000/v1"
MODEL = sys.argv[3] if len(sys.argv) > 3 else "your-model"

mdir = os.path.join(RUN, "v4", MODEL)
raw = [json.loads(x) for x in open(os.path.join(mdir, "raw.jsonl"), encoding="utf-8")]
cases = {c["id"]: c for c in suite.cases()}
ep = {"base_url": BASE, "model": MODEL, "api_key": "", "thinking": True,
      "id": "your-model", "label": "Your Model", "timeout": 1200}

out = []
for r in raw:
    if r.get("finish_reason") != "length":
        continue
    c = dict(cases[r["case"]])
    c["max_tokens"] = 16384
    c["thinking"] = True
    print(f"retest {r['case']} ...", flush=True)
    if c.get("agent"):
        res = core.run_agent(ep, c, max_turns=int(c.get("max_turns", 1) or 1))
    else:
        res = core.chat(ep, c["messages"], tools=c.get("tools"),
                        max_tokens=16384, thinking=True)
    try:
        ok, why = c["check"](res)
    except Exception as e:
        ok, why = False, f"checker error: {type(e).__name__}: {e}"
    rec = {
        "case": r["case"], "dim": r["dim"], "used8k": (r.get("usage") or {}).get("completion_tokens"),
        "used16k": (res.get("usage") or {}).get("completion_tokens"),
        "elapsed_s": res.get("elapsed_s"), "passed": bool(ok),
        "finish": res.get("finish_reason"), "detail": str(why)[:300],
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    out.append(rec)
    print(" ->", "PASS" if ok else "FAIL", rec["used16k"], rec["finish"], str(why)[:120], flush=True)
    with open(os.path.join(mdir, "retest16k.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

print("done", len(out))
