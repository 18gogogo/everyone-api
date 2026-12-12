#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eval_core.py — 共用測試引擎（多模型 / 多題庫）

設計目標
--------
1. 同一個題庫，可以跑任何 OpenAI 相容端點（vLLM / Ollama / LM Studio / 雲端 API）。
2. 每個模型分開輸出 raw.jsonl / summary.json，互不覆蓋，方便日後重跑與審計。
3. 未跑的模型一律顯示 TBD，不用 0 分代替，避免排名失真。
4. 題目可以包含可執行的程式測試（pass/fail 由真正跑單元測試決定）。

一個題庫模組只需要提供：
    SUITE_ID, TITLE, DIMENSIONS, cases()
每題格式：
    {
      "id": "dp_01", "dim": "程式除錯",
      "messages": [...], "tools": [...],   # tools 可省略
      "check": fn(res) -> (bool, str),
      "max_tokens": 2048, "thinking": True,
    }
"""
import json
import math
import os
import re
import statistics
import time
import traceback
from datetime import datetime

import requests


# ---------------------------------------------------------------- endpoint
def load_endpoint(obj):
    """dict -> normalised endpoint dict"""
    ep = {
        "id": obj["id"],
        "label": obj.get("label", obj["id"]),
        "base_url": obj["base_url"].rstrip("/"),
        "model": obj["model"],
        "api_key": obj.get("api_key", ""),
        "thinking": bool(obj.get("thinking", True)),
        "timeout": int(obj.get("timeout", 900)),
        "extra": obj.get("extra", {}) or {},
    }
    return ep


def _headers(ep):
    h = {"Content-Type": "application/json"}
    if ep["api_key"]:
        h["Authorization"] = "Bearer " + ep["api_key"]
    return h


def chat(ep, messages, tools=None, max_tokens=1024, thinking=None, temperature=0.0):
    """
    Streaming chat completion. 回傳固定欄位的 dict，連線失敗也會回傳 error，
    不會讓整個測試中斷（單題失敗只記該題）。
    """
    thinking = ep["thinking"] if thinking is None else thinking
    payload = {
        "model": ep["model"],
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if not thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    payload.update(ep.get("extra") or {})

    out = {
        "content": "", "reasoning": "", "tool_calls": [], "usage": {},
        "ttft_s": None, "elapsed_s": None, "finish_reason": None,
        "completion_tokens": None, "prompt_tokens": None, "error": None,
    }
    t0 = time.perf_counter()
    try:
        with requests.post(ep["base_url"] + "/chat/completions", json=payload,
                           headers=_headers(ep), stream=True,
                           timeout=(30, ep["timeout"])) as r:
            if r.status_code != 200:
                out["error"] = f"HTTP {r.status_code}: {r.text[:800]}"
                out["elapsed_s"] = time.perf_counter() - t0
                return out
            content, reasoning = [], []
            slots = {}
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data: "):
                    continue
                data = line[6:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except Exception:
                    continue
                if obj.get("usage"):
                    out["usage"] = obj["usage"]
                for ch in obj.get("choices", []):
                    delta = ch.get("delta") or {}
                    if delta.get("reasoning"):
                        if out["ttft_s"] is None:
                            out["ttft_s"] = time.perf_counter() - t0
                        reasoning.append(delta["reasoning"])
                    if delta.get("content"):
                        if out["ttft_s"] is None:
                            out["ttft_s"] = time.perf_counter() - t0
                        content.append(delta["content"])
                    if delta.get("tool_calls"):
                        if out["ttft_s"] is None:
                            out["ttft_s"] = time.perf_counter() - t0
                        for tc in delta["tool_calls"]:
                            idx = tc.get("index", 0)
                            slot = slots.setdefault(idx, {"id": None, "name": "", "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
                    if ch.get("finish_reason"):
                        out["finish_reason"] = ch["finish_reason"]
            out["content"] = "".join(content)
            out["reasoning"] = "".join(reasoning)
            out["tool_calls"] = [slots[k] for k in sorted(slots)]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"

    out["elapsed_s"] = time.perf_counter() - t0
    u = out.get("usage") or {}
    out["completion_tokens"] = u.get("completion_tokens")
    out["prompt_tokens"] = u.get("prompt_tokens")
    if out["completion_tokens"] is None:
        # 有些端點不回 usage；用字數粗估，summary 會標 estimated
        out["completion_tokens"] = max(1, len(out["content"]) // 3)
        out["usage"]["estimated"] = True
    if out["ttft_s"] is None and not out["error"]:
        out["ttft_s"] = out["elapsed_s"]
    return out


def decode_tps(res):
    tokens = res.get("completion_tokens")
    if not tokens:
        tokens = (res.get("usage") or {}).get("completion_tokens")
    if not tokens or not res.get("elapsed_s") or res.get("ttft_s") is None:
        return None
    gen = res["elapsed_s"] - res["ttft_s"]
    if gen <= 0.05:
        return None
    return tokens / gen


# ---------------------------------------------------------------- checks
def has(text, *words):
    t = (text or "").lower()
    return any(w.lower() in t for w in words)


def numbers(text):
    return [float(x.replace(",", "")) for x in re.findall(r"-?\d[\d,]*(?:\.\d+)?", text or "")]


def last_number(text):
    ns = numbers(text)
    return None if not ns else (str(int(ns[-1])) if ns[-1] == int(ns[-1]) else str(ns[-1]))


def extract_code(text):
    """取出第一個 ```python / ```c / ``` 區塊；沒有 fence 就整段當程式。"""
    m = re.search(r"```(?:python|py|c|cpp)?\s*\n(.*?)```", text or "", re.S | re.I)
    if m:
        return m.group(1)
    return text or ""


def json_block(text):
    """抽出第一個可解析的 JSON 物件或陣列。"""
    if not text:
        return None
    for pat in (r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", r"(\{.*\}|\[.*\])"):
        m = re.search(pat, text, re.S)
        if not m:
            continue
        raw = m.group(1)
        for cand in (raw, raw.replace("，", ",").replace("“", '"').replace("”", '"')):
            try:
                return json.loads(cand)
            except Exception:
                pass
    return None


def run_python(code, tests, timeout_s=6):
    """
    在獨立進程跑測試，避免模型寫出無窮迴圈 / sys.exit 卡死 harness。
    tests 是一段會 assert 的程式碼；成功回 (True, '')，失敗回 (False, 原因)。
    """
    import subprocess
    import sys
    import tempfile

    wrapper = code + "\n\n# ---- tests ----\n" + tests + "\nprint('OK')\n"
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(wrapper)
        path = f.name
    try:
        p = subprocess.run([sys.executable, "-I", path], capture_output=True,
                           text=True, timeout=timeout_s)
        if p.returncode == 0 and "OK" in p.stdout:
            return True, ""
        err = (p.stderr or p.stdout or "").strip().splitlines()
        return False, " | ".join(err[-3:])[:300]
    except subprocess.TimeoutExpired:
        return False, f"timeout {timeout_s}s"
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ---------------------------------------------------------------- scoring
def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    s = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - s) / d, (c + s) / d)


def pct(vals, q):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    k = (len(vals) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return vals[int(k)]
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def summarise(results, suite, endpoint):
    by_dim = {}
    for r in results:
        d = by_dim.setdefault(r["dim"], {"dim": r["dim"], "n": 0, "passed": 0,
                                         "ttft": [], "lat": [], "tps": [],
                                         "truncated": 0, "errors": 0})
        d["n"] += 1
        d["passed"] += 1 if r.get("passed") else 0
        d["truncated"] += 1 if r.get("finish_reason") == "length" else 0
        d["errors"] += 1 if r.get("error") else 0
        if r.get("ttft_s") is not None:
            d["ttft"].append(r["ttft_s"] * 1000)
        if r.get("elapsed_s") is not None:
            d["lat"].append(r["elapsed_s"] * 1000)
        t = decode_tps(r)
        if t:
            d["tps"].append(t)

    dims = []
    for d in by_dim.values():
        dims.append({
            "dimension": d["dim"], "n": d["n"], "passed": d["passed"],
            "accuracy": round(100.0 * d["passed"] / d["n"], 1) if d["n"] else None,
            "ttft_p50_ms": round(statistics.median(d["ttft"]), 1) if d["ttft"] else None,
            "ttft_p95_ms": round(pct(d["ttft"], 0.95), 1) if d["ttft"] else None,
            "latency_max_ms": round(max(d["lat"]), 1) if d["lat"] else None,
            "decode_mean_tps": round(statistics.fmean(d["tps"]), 2) if d["tps"] else None,
            "truncated": d["truncated"], "errors": d["errors"],
        })
    dims.sort(key=lambda x: x["dimension"])

    n = len(results)
    k = sum(1 for r in results if r.get("passed"))
    lo, hi = wilson(k, n)
    weights = suite.get("WEIGHTS") or {}
    weighted = None
    if weights:
        num = den = 0.0
        for d in dims:
            w = weights.get(d["dimension"])
            if w and d.get("accuracy") is not None:
                num += w * d["accuracy"]
                den += w
        weighted = round(num / den, 2) if den else None
    all_ttft = [r["ttft_s"] * 1000 for r in results if r.get("ttft_s") is not None]
    all_lat = [r["elapsed_s"] * 1000 for r in results if r.get("elapsed_s") is not None]
    all_tps = [t for t in (decode_tps(r) for r in results) if t]
    return {
        "suite": suite["SUITE_ID"],
        "suite_title": suite.get("TITLE", suite["SUITE_ID"]),
        "model_id": endpoint["id"],
        "model_label": endpoint["label"],
        "served_model": endpoint["model"],
        "base_url": endpoint["base_url"],
        "n": n, "passed": k,
        "accuracy": round(100.0 * k / n, 2) if n else None,
        "weighted_accuracy": weighted,
        "wilson95": [round(lo * 100, 1), round(hi * 100, 1)] if lo is not None else None,
        "ttft_p50_ms": round(statistics.median(all_ttft), 1) if all_ttft else None,
        "ttft_p95_ms": round(pct(all_ttft, 0.95), 1) if all_ttft else None,
        "latency_p50_ms": round(statistics.median(all_lat), 1) if all_lat else None,
        "latency_max_ms": round(max(all_lat), 1) if all_lat else None,
        "decode_mean_tps": round(statistics.fmean(all_tps), 2) if all_tps else None,
        "truncated": sum(1 for r in results if r.get("finish_reason") == "length"),
        "errors": sum(1 for r in results if r.get("error")),
        "dimensions": dims,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
    }


# ---------------------------------------------------------------- runner
def run_agent(ep, case, max_turns=5):
    """多輪工具 Agent：真係逐輪呼叫模型，工具結果由 mocks 提供。"""
    max_turns = int(case.get("max_turns", max_turns) or max_turns)
    messages = [dict(m) for m in case["messages"]]
    called = []
    turns = []
    last = None
    t0 = time.perf_counter()
    first_ttft = None
    prompt_tokens = completion_tokens = reasoning_tokens = 0
    for turn in range(max_turns):
        r = chat(ep, messages, tools=case.get("tools"),
                 max_tokens=case.get("max_tokens", 1024),
                 thinking=case.get("thinking"))
        last = r
        if first_ttft is None and r.get("ttft_s") is not None:
            first_ttft = r["ttft_s"]
        prompt_tokens += r.get("prompt_tokens") or 0
        completion_tokens += r.get("completion_tokens") or 0
        reasoning_tokens += len(r.get("reasoning") or "") // 3
        if r.get("error"):
            break
        if not r.get("tool_calls"):
            break
        tcs = []
        for i, tc in enumerate(r["tool_calls"]):
            tcs.append({
                "id": tc.get("id") or f"call_{turn}_{i}", "type": "function",
                "function": {"name": tc.get("name") or "", "arguments": tc.get("arguments") or "{}"},
            })
        turns.append([tc.get("name") or "" for tc in r["tool_calls"]])
        messages.append({"role": "assistant", "content": r.get("content") or None, "tool_calls": tcs})
        for i, tc in enumerate(r["tool_calls"]):
            name = tc.get("name") or ""
            try:
                args = json.loads(tc.get("arguments") or "{}")
            except Exception:
                args = {}
            called.append({"name": name, "args": args})
            fn = (case.get("mocks") or {}).get(name)
            try:
                result = fn(args) if fn else {"error": "unknown tool"}
            except Exception as e:
                result = {"error": f"{type(e).__name__}: {e}"}
            messages.append({"role": "tool", "tool_call_id": tcs[i]["id"],
                             "content": json.dumps(result, ensure_ascii=False)})

    elapsed = time.perf_counter() - t0
    return {
        "content": (last or {}).get("content", ""),
        "reasoning": (last or {}).get("reasoning", ""),
        "tool_calls": (last or {}).get("tool_calls", []),
        "called": called,
        "turns": turns,
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
        "ttft_s": first_ttft,
        "elapsed_s": elapsed,
        "finish_reason": (last or {}).get("finish_reason"),
        "completion_tokens": completion_tokens,
        "prompt_tokens": prompt_tokens,
        "error": (last or {}).get("error"),
    }


def run_suite(endpoint, suite, outdir, progress=print, repeat=1, stop_after=None):
    os.makedirs(outdir, exist_ok=True)
    raw_path = os.path.join(outdir, "raw.jsonl")
    cases = suite["cases"]()
    if stop_after:
        cases = cases[:stop_after]

    results = []
    t_start = time.time()
    with open(raw_path, "w", encoding="utf-8") as raw:
        for i, case in enumerate(cases, 1):
            attempts = []
            passed = False
            detail = ""
            for _ in range(max(1, repeat)):
                if case.get("agent"):
                    res = run_agent(endpoint, case)
                else:
                    res = chat(endpoint, case["messages"], tools=case.get("tools"),
                               max_tokens=case.get("max_tokens", 1024),
                               thinking=case.get("thinking"))
                try:
                    okay, why = case["check"](res)
                except Exception:
                    okay, why = False, "checker error: " + traceback.format_exc(limit=1)
                attempts.append({**res, "passed": bool(okay), "detail": why})
                detail = why
                if not okay:
                    break
                passed = True
            last = attempts[-1]
            rec = {
                "suite": suite["SUITE_ID"], "case": case["id"], "dim": case["dim"],
                "passed": passed, "detail": detail,
                "content": last["content"], "reasoning": last["reasoning"],
                "tool_calls": last["tool_calls"], "usage": last["usage"],
                "ttft_s": last["ttft_s"], "elapsed_s": last["elapsed_s"],
                "finish_reason": last["finish_reason"], "error": last["error"],
                "called": last.get("called"),
                "turns": last.get("turns"),
                "attempts": len(attempts),
                "ts": datetime.now().isoformat(timespec="seconds"),
            }
            results.append(rec)
            raw.write(json.dumps(rec, ensure_ascii=False) + "\n")
            raw.flush()
            head = "PASS" if passed else "FAIL"
            ttft = f"{rec['ttft_s']*1000:.0f}ms" if rec["ttft_s"] else "TBD"
            tps = decode_tps(rec)
            tps_s = f"{tps:.1f}t/s" if tps else "TBD"
            progress(f"[{i}/{len(cases)}] {case['id']:<8} {case['dim']:<12} "
                     f"{head} ttft={ttft:<8} {tps_s:<8} {detail[:90]}")

    summary = summarise(results, suite, endpoint)
    summary["wall_clock_s"] = round(time.time() - t_start, 1)
    with open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    with open(os.path.join(outdir, "cases.json"), "w", encoding="utf-8") as f:
        json.dump([{k: v for k, v in c.items() if k != "check"} for c in cases],
                  f, ensure_ascii=False, indent=2, default=str)
    return summary


# ---------------------------------------------------------------- compare
def compare(summaries, outdir, suite_title=""):
    """
    summaries: list of summary dict（可以包含 n=0 的 TBD 佔位）
    產出 compare.json / compare.md；TBD 不會被當成 0 分。
    """
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "compare.json"), "w", encoding="utf-8") as f:
        json.dump(summaries, f, ensure_ascii=False, indent=2)

    rows = sorted(summaries, key=lambda s: (-(s.get("accuracy") or -1), s.get("model_id", "")))
    lines = []
    title = suite_title or (rows[0].get("suite_title") if rows else "")
    lines.append(f"# 模型對比 — {title}")
    lines.append("")
    lines.append("> 同題、同順序、temperature=0。未跑的模型顯示 **TBD**，不計 0 分、不參與排名。")
    lines.append("")
    lines.append("| 模型 | 分數 | 加權 | 答對/題數 | 95% 區間 | 首字中位數 | 出字速度 | 最慢一題 | 狀態 |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for s in rows:
        if not s.get("n"):
            lines.append(f"| {s.get('model_label') or s.get('model_id')} | TBD | TBD | TBD | TBD | TBD | TBD | TBD | 未測 |")
            continue
        acc = f"{s['accuracy']:.1f}%"
        w = f"{s['weighted_accuracy']:.1f}%" if s.get("weighted_accuracy") is not None else "—"
        ci = f"{s['wilson95'][0]:.0f}–{s['wilson95'][1]:.0f}" if s.get("wilson95") else "TBD"
        ttft = f"{s['ttft_p50_ms']:.0f} ms" if s.get("ttft_p50_ms") else "TBD"
        tps = f"{s['decode_mean_tps']:.1f} tok/s" if s.get("decode_mean_tps") else "TBD"
        mx = f"{s['latency_max_ms']/1000:.1f} s" if s.get("latency_max_ms") else "TBD"
        note = "有截斷" if s.get("truncated") else ("有錯誤" if s.get("errors") else "完成")
        lines.append(f"| {s['model_label']} | {acc} | {w} | {s['passed']}/{s['n']} | {ci} | {ttft} | {tps} | {mx} | {note} |")

    dims = sorted({d["dimension"] for s in summaries for d in s.get("dimensions", [])})
    if dims:
        lines.append("")
        lines.append("## 分項（每格＝答對/題數）")
        lines.append("")
        header = "| 能力 | " + " | ".join(s["model_label"] for s in rows) + " |"
        lines.append(header)
        lines.append("|---|" + "---:|" * len(rows))
        for dim in dims:
            cells = []
            for s in rows:
                d = next((x for x in s.get("dimensions", []) if x["dimension"] == dim), None)
                cells.append(f"{d['passed']}/{d['n']}" if d else "TBD")
            lines.append(f"| {dim} | " + " | ".join(cells) + " |")

    md = "\n".join(lines) + "\n"
    with open(os.path.join(outdir, "compare.md"), "w", encoding="utf-8") as f:
        f.write(md)
    return md
