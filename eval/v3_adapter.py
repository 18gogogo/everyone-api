#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v3_adapter.py — 把 intelligence_eval_v3.py 的 53 題包成 eval_core 題庫，
令同一個 eval_multi.py 可以一次跑 v3（推理/指令/工具/JSON/記憶/長文/代碼/
商業/Agent）同 debug-v1（除錯/逆向/系統），用同一格式出對比表。

v3 本身仍可獨立執行，兩者共用同一份題目與 checker。
"""
import os

os.environ.setdefault("EVAL_OUTDIR", "/tmp/v3_adapter_import")

import intelligence_eval_v3 as v3  # noqa: E402

SUITE_ID = "v3-hard"
TITLE = "通用能力 v3（53 題）"
DIMENSIONS = ["進階推理", "指令遵循", "工具調用", "JSON 結構化", "多輪記憶",
              "長上下文 / Lost-in-middle", "代碼 pass@1", "商業實用", "多步 Agent"]
# v3 沒有預設權重；平均分配，避免「題數多的維度」自動佔優。
WEIGHTS = {d: 1 for d in DIMENSIONS}

_AGENT_SYSTEM = "今天是 2026-12-06。你可以使用工具。請先呼叫工具取得資料，再根據結果回答；不要假裝呼叫工具。"

# v3 的 checker 是為 v3 自己的 runner 寫的，tool_calls 是 OpenAI 嵌套格式：
#   {"id": ..., "function": {"name": ..., "arguments": ...}}
# eval_core 內部用扁平格式：
#   {"id": ..., "name": ..., "arguments": ...}
# 這裡在交給 checker 前轉回嵌套格式，避免「工具名稱空白」的假失敗。
def _normalise_tool_calls(result):
    calls = []
    for tc in result.get("tool_calls") or []:
        if "function" in tc:
            calls.append(tc)
            continue
        calls.append({
            "id": tc.get("id") or "",
            "type": "function",
            "function": {
                "name": tc.get("name") or "",
                "arguments": tc.get("arguments") or "{}",
            },
        })
    out = dict(result)
    out["tool_calls"] = calls
    return out


def _check_with_normalised_tools(check):
    def wrapped(result):
        return check(_normalise_tool_calls(result))
    return wrapped


def cases():
    out = []
    for c in v3.selected_cases():
        if "agent" in c:
            cid, dim, task, tools, mocks, check = c["agent"]

            def agent_check(r, check=check):
                score, detail = check({
                    "called": r.get("called") or [],
                    "final": r.get("content") or "",
                    "results": [],
                })
                return bool(score), detail

            out.append({
                "id": cid, "dim": dim, "agent": True,
                "messages": [{"role": "system", "content": _AGENT_SYSTEM},
                             {"role": "user", "content": task}],
                "tools": tools, "mocks": mocks, "check": agent_check,
                "max_tokens": 1024, "thinking": True,
            })
        elif c.get("kind") == "code":
            tests = c["tests"]

            def code_check(r, tests=tests):
                score, detail = v3.run_code_case(_normalise_tool_calls(r), tests)
                return bool(score), detail

            out.append({
                "id": c["id"], "dim": c["dim"], "messages": c["messages"],
                "check": code_check,
                # v3 舊 runner 會在 length 時逐次加倍到 8192；這裡直接給足，
                # 避免思考模式被 512/1024/3072 的舊上限截斷。
                "max_tokens": 8192,
                "thinking": c.get("thinking", True),
            })
        else:
            out.append({
                "id": c["id"], "dim": c["dim"], "messages": c["messages"],
                "tools": c.get("tools"),
                "check": _check_with_normalised_tools(c["check"]),
                "max_tokens": 8192,
                "thinking": c.get("thinking", True),
            })
    return out
