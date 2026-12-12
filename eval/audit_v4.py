#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Re-apply the current rubric to an existing v4 run (no model calls).

Use this after fixing checker synonyms / false negatives. It does not change
raw.jsonl or summary.json; it writes audit.json next to them.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import debug_suite_v4 as suite


def main(run_dir):
    raw = [json.loads(x) for x in open(os.path.join(run_dir, "raw.jsonl"), encoding="utf-8")]
    cases = {c["id"]: c for c in suite.cases()}
    weights = suite.WEIGHTS
    changed = []
    audited = []
    for r in raw:
        c = cases.get(r["case"])
        if not c:
            audited.append(r)
            continue
        rec = dict(r)
        try:
            ok, why = c["check"](rec)
        except Exception as e:
            ok, why = bool(r.get("passed")), "audit error: %s: %s" % (type(e).__name__, e)
        rec["passed_before"] = bool(r.get("passed"))
        rec["passed"] = bool(ok)
        rec["detail_audit"] = str(why)[:300]
        audited.append(rec)
        if rec["passed"] != rec["passed_before"]:
            changed.append(rec)

    dim = {}
    for r in audited:
        d = dim.setdefault(r["dim"], {"n": 0, "passed": 0})
        d["n"] += 1
        d["passed"] += 1 if r["passed"] else 0
    total_n = len(audited)
    total_passed = sum(1 for r in audited if r["passed"])
    weighted = sum(weights.get(k, 0) * (100.0 * v["passed"] / v["n"])
                   for k, v in dim.items()) / sum(weights.get(k, 0) for k in dim) if dim else 0
    before_passed = sum(1 for r in audited if r.get("passed_before"))

    out = {
        "run_dir": run_dir,
        "before_passed": before_passed,
        "after_passed": total_passed,
        "n": total_n,
        "after_weighted": round(weighted, 2),
        "changed": [{
            "case": r["case"], "dim": r["dim"],
            "before": r["passed_before"], "after": r["passed"],
            "finish": r.get("finish_reason"),
            "detail_before": (r.get("detail") or "")[:200],
            "detail_audit": r["detail_audit"],
        } for r in changed],
        "dimensions": dim,
    }
    path = os.path.join(run_dir, "audit.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: out[k] for k in ("before_passed", "after_passed", "n",
                                          "after_weighted")}, ensure_ascii=False))
    for r in changed:
        print("CHANGED", r["case"], r["dim"], r["passed_before"], "->", r["passed"],
              "|", r["detail_audit"][:140])
    print("wrote", path)


if __name__ == "__main__":
    main(sys.argv[1])
