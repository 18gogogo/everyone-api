#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fill index.template.html with v4 + speed data, write index.html."""
import html
import json
import os
import statistics
import sys


def pct(vals, p):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    k = (len(vals) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(vals) - 1)
    return vals[f] + (vals[c] - vals[f]) * (k - f)


def fmt_int(v):
    return f"{int(round(v)):,}"


def fmt_s(v, digits=3):
    return f"{v:.{digits}f}"


WEIGHTS = {
    "深度除錯": 30, "逆向工程": 15, "系統與併發": 15, "記憶體與安全": 15,
    "構建與工具鏈": 8, "大型碼庫定位": 9, "除錯 Agent": 8,
}
DESC = {
    "深度除錯": "12 題真實 bug；即場跑單元測試",
    "逆向工程": "asm、struct padding、ELF、protobuf、bit trick",
    "系統與併發": "deadlock、race、async 阻塞、N+1",
    "記憶體與安全": "UAF、overflow、整數溢出、TOCTOU；3 題 C sanitizer",
    "構建與工具鏈": "linker、glibc、systemd、Docker、CMake",
    "大型碼庫定位": "1,200+ 行碼中找唯一問題函數",
    "除錯 Agent": "先跑測試、再 grep、再 patch；防提示注入",
}
CODE_IDS = {"v4_sec_01", "v4_sec_02", "v4_sec_03"}


def load(run_dir):
    raw = [json.loads(x) for x in open(os.path.join(run_dir, "raw.jsonl"), encoding="utf-8")]
    summ = json.load(open(os.path.join(run_dir, "summary.json"), encoding="utf-8"))
    audit_path = os.path.join(run_dir, "audit.json")
    audit = json.load(open(audit_path, encoding="utf-8")) if os.path.exists(audit_path) else None
    return raw, summ, audit


def wilson95(passed, n, z=1.96):
    if not n:
        return (0.0, 0.0)
    p = passed / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return (max(0.0, center - half) * 100, min(1.0, center + half) * 100)


def main(run_dir, template, out, run_label=None):
    raw, summ, audit = load(run_dir)
    tpl = open(template, encoding="utf-8").read()

    # 評分規則修正後的人工複核：只覆寫該題的 passed，其餘用量與延遲不變。
    changed = {}
    if audit:
        changed = {c["case"]: c for c in audit.get("changed", [])}
        for r in raw:
            c = changed.get(r["case"])
            if c:
                r["passed_before"] = c["before"]
                r["passed"] = c["after"]

    # 以覆寫後的 passed 重算總分與各維度，避免 summary.json 與報告不一致。
    dim_stats = {}
    for r in raw:
        d = dim_stats.setdefault(r["dim"], {"n": 0, "passed": 0})
        d["n"] += 1
        d["passed"] += 1 if r.get("passed") else 0
    summ_dims = {d["dimension"]: d for d in summ.get("dimensions", [])}
    dim_list = []
    for name, st in dim_stats.items():
        base = summ_dims.get(name, {})
        dim_list.append({
            "dimension": name,
            "n": st["n"],
            "passed": st["passed"],
            "accuracy": 100.0 * st["passed"] / st["n"] if st["n"] else 0.0,
            "ttft_p50_ms": base.get("ttft_p50_ms", 0.0),
            "latency_max_ms": base.get("latency_max_ms", 0.0),
        })
    passed_total = sum(1 for r in raw if r.get("passed"))
    n_total = len(raw)
    acc_total = 100.0 * passed_total / n_total if n_total else 0.0
    weighted = (sum(WEIGHTS.get(d["dimension"], 0) * d["accuracy"] for d in dim_list)
                / sum(WEIGHTS.get(d["dimension"], 0) for d in dim_list)
                if dim_list else 0.0)
    wilson = wilson95(passed_total, n_total)

    lat = [r["elapsed_s"] * 1000 for r in raw if r.get("elapsed_s")]
    ttft = [r["ttft_s"] * 1000 for r in raw if r.get("ttft_s") is not None]
    dec = []
    comp = 0
    reason = 0
    toks = []
    for r in raw:
        u = r.get("usage") or {}
        c = int(u.get("completion_tokens") or 0)
        rt = int((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
        comp += c
        reason += rt
        if c:
            toks.append(c)
        if c and r.get("elapsed_s") and r.get("ttft_s") is not None:
            dt = r["elapsed_s"] - r["ttft_s"]
            if dt > 0:
                dec.append(c / dt)

    # per-dimension latency p50
    by_dim = {}
    for r in raw:
        by_dim.setdefault(r["dim"], []).append(r)
    dim_lat = {d: pct([x["elapsed_s"] * 1000 for x in rs if x.get("elapsed_s")], 50)
               for d, rs in by_dim.items()}

    dim_rows = []
    order = ["深度除錯", "逆向工程", "系統與併發", "記憶體與安全",
             "構建與工具鏈", "大型碼庫定位", "除錯 Agent"]
    dims = {d["dimension"]: d for d in dim_list}
    for name in order:
        d = dims.get(name)
        if not d:
            continue
        n, passed = d["n"], d["passed"]
        acc = 100.0 * passed / n if n else 0
        w = WEIGHTS.get(name, 0)
        pill = "pass" if acc >= 99.9 else ("warn" if acc >= 60 else "na")
        if passed == n:
            note = "全對；這組沒有明顯短板。"
        elif n <= 2:
            note = f"{n - passed} 題未過；樣本少，當方向參考。"
        elif acc >= 80:
            note = f"{n - passed} 題未過；其餘都落地。"
        else:
            note = f"{n - passed} 題未過；先看失敗原因。"
        dim_rows.append(
            "<tr>"
            f'<td><div class="test-name">{html.escape(name)} <small>{DESC.get(name, "")}</small></div></td>'
            f'<td class="num">{w}%</td>'
            f'<td class="num">{passed}/{n}</td>'
            f'<td class="num"><span class="score">{acc:.1f}%</span></td>'
            f'<td class="num">{d.get("ttft_p50_ms", 0)/1000:.3f} 秒</td>'
            f'<td class="num">{dim_lat.get(name, 0)/1000:.1f} / {d.get("latency_max_ms", 0)/1000:.1f} 秒</td>'
            f'<td><span class="pill {pill}">{"全對" if passed == n else ("大部分" if acc >= 80 else "有缺口")}</span> {note}</td>'
            "</tr>"
        )

    fails = [r for r in raw if not r.get("passed")]
    fail_rows = []
    for r in fails:
        u = r.get("usage") or {}
        rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens")
        fin = r.get("finish_reason")
        content = (r.get("content") or "").strip()
        if fin == "length" and not content:
            reason_txt = "思考用盡額度，沒有交出答案。"
        elif fin == "length":
            reason_txt = "答案被輸出上限截斷。"
        else:
            reason_txt = (r.get("detail") or "")[:90]
        fail_rows.append(
            "<tr>"
            f'<td><code>{html.escape(r["case"])}</code></td>'
            f'<td>{html.escape(r["dim"])}</td>'
            f'<td><span class="pill {"warn" if fin == "length" else "na"}">{html.escape(str(fin))}</span></td>'
            f'<td class="num">{fmt_int(u.get("completion_tokens") or 0)}<br><small style="color:var(--muted)">草稿 {fmt_int(rt or 0)}</small></td>'
            f'<td class="num">{r.get("elapsed_s", 0):.1f} 秒</td>'
            f'<td>{html.escape(reason_txt)}</td>'
            "</tr>"
        )
    if not fail_rows:
        fail_rows.append('<tr><td colspan="6" style="color:var(--muted)">全部 40 題都過；沒有失敗題。</td></tr>')

    slow = sorted(raw, key=lambda r: r.get("elapsed_s") or 0, reverse=True)[:5]
    slow_rows = []
    for r in slow:
        u = r.get("usage") or {}
        rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        pill = "pass" if r.get("passed") else "warn"
        slow_rows.append(
            "<tr>"
            f'<td><code>{html.escape(r["case"])}</code></td>'
            f'<td>{html.escape(r["dim"])}</td>'
            f'<td class="num">{r.get("elapsed_s", 0):.1f} 秒</td>'
            f'<td class="num">{fmt_int(u.get("completion_tokens") or 0)}</td>'
            f'<td class="num">{fmt_int(rt)}</td>'
            f'<td><span class="pill {pill}">{"過" if r.get("passed") else "未過"}</span></td>'
            "</tr>"
        )

    # code cases: 12 python fixes + 3 C sanitizer
    code_cases = [r for r in raw if r["dim"] == "深度除錯" or r["case"] in CODE_IDS]
    code_pass = sum(1 for r in code_cases if r.get("passed"))

    # weakest dimension with n>=3
    cand = [d for d in dim_list if d["n"] >= 3]
    weak_txt = ""
    if cand:
        if all(d["passed"] == d["n"] for d in cand):
            weak_txt = "七組全部答對，這次沒有明顯短板。"
        else:
            weakest = min(cand, key=lambda d: (d["passed"] / d["n"], -d["n"]))
            acc = 100.0 * weakest["passed"] / weakest["n"]
            weak_txt = f"最弱一組是「{weakest['dimension']}」{weakest['passed']}/{weakest['n']}（{acc:.0f}%）。"

    trunc = summ.get("truncated") or 0
    if weighted >= 88 and trunc <= 2:
        verdict = f"除錯能力強，大部分真實 bug 都落地；{weak_txt}長題仍要預留時間。"
    elif weighted >= 75:
        verdict = f"整體可用，但難題會想很久；{weak_txt}先給 16K 與 2–3 分鐘 timeout；如果仍然只有 reasoning、沒有 content，便要拆題或換方法，不能一直加預算。"
    elif weighted >= 60:
        verdict = f"短題沒有問題，難題明顯吃力；{weak_txt}建議先給 16K 預算，再判斷是否真的不會。"
    else:
        verdict = f"進階除錯的失敗率偏高；{weak_txt}需要工具、分段或更強模型補位。"

    callout = (
        f"{trunc} 題的 finish_reason 是 length，代表模型在標準輸出預算內把 token 用完，"
        "不是答案錯誤。這些題目另外用 16K 重測，結果見下表；正式判讀請同時看「標準預算」和「能力上限 16K」。"
        if trunc else
        "全部題目都在標準輸出預算內完成，沒有因為長度上限而交白卷；這代表分數反映的是答案對錯，不是預算不足。"
    )
    if trunc >= 5:
        callout += (" 實際使用時，建議把 max_tokens 設到 16K，並在客戶端設 2–3 分鐘 timeout；"
                    "如果一直只有 reasoning、沒有 content，應取消重試或先把題目拆細，不要讓一個請求無限期占用 GPU。")
    flipped = [c for c in changed.values() if c.get("after") and not c.get("before")]
    audit_line = ""
    if flipped:
        audit_line = (f"；原始 run {audit.get('before_passed')}/{audit.get('n')}，"
                      f"{len(flipped)} 題 checker 假陰性經 audit 改判")
    if flipped:
        names = "、".join(c["case"] for c in flipped)
        callout += (f" 另外，{len(flipped)} 題（{names}）在人工複核評分規則後由未過改為通過；"
                    f"原始 summary 保留 {audit.get('before_passed')}/{audit.get('n')}，"
                    "前後對照記錄在 audit.json，分數並非重跑模型所得。")

    retest_rows = []
    retest_path = os.path.join(run_dir, "retest16k.json")
    retests = []
    if os.path.exists(retest_path):
        retests = json.load(open(retest_path, encoding="utf-8"))
    retest_pass = sum(1 for r in retests if r.get("passed"))
    retest_total = len(retests)
    orig_pass = {r["case"]: bool(r.get("passed")) for r in raw}
    gained = sum(1 for r in retests if r.get("passed") and not orig_pass.get(r["case"]))
    passed16 = passed_total + gained
    # weighted score with 16K retest substituted
    dim_pass16 = {d["dimension"]: d["passed"] for d in dim_list}
    dim_n = {d["dimension"]: d["n"] for d in dim_list}
    for r in retests:
        if (r.get("passed") and not orig_pass.get(r["case"])
                and r.get("dim") in dim_pass16):
            dim_pass16[r["dim"]] += 1
    weighted16 = (sum(WEIGHTS.get(d, 0) * (100.0 * dim_pass16[d] / dim_n[d])
                      for d in dim_pass16) / sum(WEIGHTS.get(d, 0) for d in dim_pass16)
                  if dim_pass16 else weighted)
    code_pass16 = code_pass + sum(1 for r in retests if r.get("passed")
                                  and not orig_pass.get(r["case"])
                                  and (r.get("dim") == "深度除錯" or r.get("case") in CODE_IDS))
    if retests:
        for r in retests:
            pill = "pass" if r.get("passed") else "warn"
            retest_rows.append(
                "<tr>"
                f'<td><code>{html.escape(r["case"])}</code></td>'
                f'<td>{html.escape(r.get("dim", ""))}</td>'
                f'<td class="num">{fmt_int(r.get("used8k") or 0)}</td>'
                f'<td class="num">{fmt_int(r.get("used16k") or 0)}</td>'
                f'<td class="num">{(r.get("elapsed_s") or 0):.1f} 秒</td>'
                f'<td><span class="pill {pill}">{"通過" if r.get("passed") else "仍未過"}</span> '
                f'{html.escape((r.get("detail") or "")[:80])}</td>'
                "</tr>"
            )
    else:
        msg = "沒有題目被截斷，不需要 16K 重測。" if not trunc else "16K 重測未完成。"
        retest_rows.append(f'<tr><td colspan="6" style="color:var(--muted)">{msg}</td></tr>')

    vals = {
        "V4_PASSED": str(passed_total),
        "V4_N": str(n_total),
        "V4_ACC": f"{acc_total:.1f}",
        "V4_WEIGHTED": f"{weighted:.1f}",
        "V4_WILSON_LO": f"{wilson[0]:.1f}",
        "V4_WILSON_HI": f"{wilson[1]:.1f}",
        "V4_TTFT_P50": f"{pct(ttft, 50)/1000:.3f}",
        "V4_TTFT_P95": f"{pct(ttft, 95)/1000:.3f}",
        "V4_LAT_P50": f"{pct(lat, 50)/1000:.1f}",
        "V4_LAT_P95": f"{pct(lat, 95)/1000:.1f}",
        "V4_LAT_MAX": f"{max(lat)/1000:.1f}",
        "V4_DECODE": f"{statistics.mean(dec):.1f}",
        "V4_REASON_SHARE": f"{100.0*reason/comp:.1f}" if comp else "0.0",
        "V4_TRUNC": str(trunc),
        "V4_ERRORS": str(summ.get("errors") or 0),
        "V4_WALL_MIN": f"{(summ.get('wall_clock_s') or 0)/60:.0f}",
        "V4_CODE_PASS": str(code_pass),
        "V4_CODE_TOTAL": str(len(code_cases)),
        "V4_TOKENS_P50": fmt_int(pct(toks, 50) or 0),
        "V4_TOKENS_MEAN": fmt_int(statistics.mean(toks) if toks else 0),
        "V4_TOKENS_P95": fmt_int(pct(toks, 95) or 0),
        "V4_DIM_ROWS": "\n".join(dim_rows),
        "V4_FAIL_ROWS": "\n".join(fail_rows),
        "V4_SLOW_ROWS": "\n".join(slow_rows),
        "V4_RETEST_ROWS": "\n".join(retest_rows),
        "V4_VERDICT_SUB": verdict,
        "V4_CALLOUT": callout,
        "V4_RUN": run_label or os.path.basename(os.path.abspath(run_dir)),
        "V4_PASSED_16K": str(passed16),
        "V4_WEIGHTED_16K": f"{weighted16:.1f}",
        "V4_CODE_PASS_16K": str(code_pass16),
        "V4_RETEST_PASS": str(retest_pass),
        "V4_RETEST_TOTAL": str(retest_total),
        "V4_AUDIT_LINE": audit_line,
        # speed (from speed_20261209 raw summary)
        "SPEED_TTFT_P50": "0.157",
        "SPEED_TTFT_P95": "0.262",
        "SPEED_TPS_P50": "39.6",
        "SPEED_TPS_MEAN": "46.3",
        "SPEED_TPS_MAX": "75.2",
        "SPEED_TPOT_P50": "25.2",
        "SPEED_TPOT_P95": "30.2",
        "SPEED_MTP_P50": "60.7",
        "SPEED_MTP_LEN": "2.82",
    }
    for k, v in vals.items():
        tpl = tpl.replace("{{" + k + "}}", v)
    if "{{" in tpl:
        missing = sorted({x.split("}}")[0] for x in tpl.split("{{")[1:]})
        print("WARNING unresolved:", missing[:20])
    open(out, "w", encoding="utf-8", newline="").write(tpl)
    print("wrote", out, "passed", vals["V4_PASSED"], "/", vals["V4_N"], "weighted", vals["V4_WEIGHTED"])


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3],
         sys.argv[4] if len(sys.argv) > 4 else None)
