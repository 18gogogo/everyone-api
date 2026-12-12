#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Print report-ready metrics from a summary.json + raw.jsonl pair."""
import json
import statistics
import sys

base = sys.argv[1]
s = json.load(open(base + "/summary.json", encoding="utf-8"))
rows = [json.loads(x) for x in open(base + "/raw.jsonl", encoding="utf-8")]


def pct(vals, q):
    vals = sorted(vals)
    if not vals:
        return None
    k = (len(vals) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


completion = [r["usage"]["completion_tokens"] for r in rows if r.get("usage")]
reasoning = [r["usage"]["completion_tokens_details"]["reasoning_tokens"] for r in rows
             if r.get("usage") and r["usage"].get("completion_tokens_details")]
lat = [r["elapsed_s"] * 1000 for r in rows]
ttft = [r["ttft_s"] * 1000 for r in rows if r.get("ttft_s") is not None]

print("OVERALL", s["passed"], "/", s["n"], "accuracy", s["accuracy"],
      "weighted", s.get("weighted_accuracy"), "wilson", s.get("wilson95"))
print("TTFT p50/p95 ms", round(pct(ttft, .5), 1), round(pct(ttft, .95), 1))
print("LAT p50/p95/max ms", round(pct(lat, .5), 1), round(pct(lat, .95), 1), round(max(lat), 1))
print("COMPLETION median/mean/p95", statistics.median(completion),
      round(statistics.fmean(completion), 1), round(pct(completion, .95), 1))
print("REASONING share", round(100 * sum(reasoning) / sum(completion), 1), "%",
      "avg", round(statistics.fmean(reasoning), 1))
print("FINISH", {k: sum(1 for r in rows if r["finish_reason"] == k)
                 for k in {r["finish_reason"] for r in rows}})
print()
for d in s["dimensions"]:
    print("DIM", d["dimension"], f"{d['passed']}/{d['n']}", d["accuracy"],
          "ttft50", d["ttft_p50_ms"], "latmax", d["latency_max_ms"],
          "tps", d["decode_mean_tps"], "trunc", d["truncated"])
print()
for r in rows:
    if not r["passed"]:
        print("FAIL", r["case"], r["dim"], r["finish_reason"],
              r.get("usage"), "|", (r.get("detail") or "")[:140])
print()
for r in sorted(rows, key=lambda x: -x["elapsed_s"])[:5]:
    print("SLOW", r["case"], round(r["elapsed_s"], 1),
          (r.get("usage") or {}).get("completion_tokens"), r["finish_reason"])
