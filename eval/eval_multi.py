#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eval_multi.py — 一個指令，同題比較多個模型

用法
----
  python3 eval_multi.py --list
  python3 eval_multi.py --models your-model --suite debug
  python3 eval_multi.py --models all --suite debug,v3
  python3 eval_multi.py --models your-model,newmodel --suite debug --repeat 1
  python3 eval_multi.py --discover http://127.0.0.1:8000/v1

加一個新模型：在 models.json 的 models 陣列加三行（id / base_url / model）。
未跑的模型在對比表顯示 TBD，不會當成 0 分，也不會參與排名。

輸出
----
  runs/<時間>/<suite>/<model>/raw.jsonl     逐題原始回答、耗時、token
  runs/<時間>/<suite>/<model>/summary.json  分項分數、TTFT、出字速度
  runs/<時間>/<suite>/compare.md            同一題庫的橫向對比
  runs/<時間>/index.md                      本次所有題庫的入口
"""
import argparse
import json
import os
import re
import sys
import time

import eval_core as core

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "models.json")
SUITES = {
    "debug": ("debug_suite", "除錯 / 編程 / 逆向 專項"),
    "v3": ("v3_adapter", "通用能力 v3"),
    "v4": ("debug_suite_v4", "進階除錯 / 逆向 / 系統 v4"),
}


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.setdefault("models", [])
    return cfg


def save_config(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def slug(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")[:60] or "model"


def load_suite(name):
    mod_name, label = SUITES[name]
    mod = __import__(mod_name)
    return {
        "name": name,
        "SUITE_ID": getattr(mod, "SUITE_ID", name),
        "TITLE": getattr(mod, "TITLE", label),
        "WEIGHTS": getattr(mod, "WEIGHTS", None),
        "DIMENSIONS": getattr(mod, "DIMENSIONS", []),
        "cases": mod.cases,
    }


def discover(base_url, cfg, config_path):
    import requests
    base_url = base_url.rstrip("/")
    r = requests.get(base_url + "/models", timeout=15)
    r.raise_for_status()
    data = r.json().get("data", [])
    existing = {m.get("model") for m in cfg["models"]}
    added = []
    for item in data:
        model = item.get("id")
        if not model or model in existing:
            continue
        entry = {
            "id": slug(model), "label": model, "base_url": base_url,
            "model": model, "api_key": "", "thinking": True, "enabled": True,
        }
        cfg["models"].append(entry)
        existing.add(model)
        added.append(entry)
    if added:
        save_config(config_path, cfg)
    print(f"discover: {len(added)} new model(s) from {base_url}")
    for e in added:
        print(f"  + {e['id']:<28} model={e['model']}")
    return added


def main():
    ap = argparse.ArgumentParser(description="同題多模型對比")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--list", action="store_true", help="列出已設定模型")
    ap.add_argument("--models", default="all", help="逗號分隔的 id，或 all")
    ap.add_argument("--suite", default="debug", help="debug / v3 / 逗號分隔")
    ap.add_argument("--out", default="", help="輸出目錄（預設 runs/<時間>）")
    ap.add_argument("--repeat", type=int, default=1, help="每題重跑次數（全部通過才算過）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 題（快速驗證）")
    ap.add_argument("--only", default="", help="只跑指定題目 id（逗號分隔，快速驗證）")
    ap.add_argument("--discover", default="", help="查詢 /v1/models 並加入 models.json")
    ap.add_argument("--dry", action="store_true", help="只顯示將要跑的組合")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.discover:
        discover(args.discover, cfg, args.config)
        if not args.models or args.models == "all":
            return

    if args.list:
        print(f"{'id':<30} {'model':<34} base_url")
        for m in cfg["models"]:
            flag = "" if m.get("enabled", True) else "  (disabled)"
            print(f"{m['id']:<30} {m['model']:<34} {m['base_url']}{flag}")
        return

    if not cfg["models"]:
        sys.exit("models.json 沒有任何模型；用 --discover 或手動加入。")

    if args.models == "all":
        chosen = [m for m in cfg["models"] if m.get("enabled", True)]
    else:
        want = {x.strip() for x in args.models.split(",") if x.strip()}
        chosen = [m for m in cfg["models"] if m["id"] in want or m["model"] in want]
        missing = want - {m["id"] for m in chosen} - {m["model"] for m in chosen}
        if missing:
            sys.exit(f"找不到模型：{', '.join(sorted(missing))}；用 --list 查看。")

    suite_names = [s.strip() for s in args.suite.split(",") if s.strip()]
    for s in suite_names:
        if s not in SUITES:
            sys.exit(f"未知題庫 {s}；可用：{', '.join(SUITES)}")

    out_root = args.out or os.path.join(HERE, "runs", time.strftime("multi_%Y%m%d_%H%M%S"))
    os.makedirs(out_root, exist_ok=True)

    print(f"run dir : {out_root}")
    print(f"models  : {', '.join(m['id'] for m in chosen)}")
    print(f"suites  : {', '.join(suite_names)}")
    if args.dry:
        return

    index = ["# 多模型測試", "", f"時間：{time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    for sname in suite_names:
        suite = load_suite(sname)
        if args.only:
            want_ids = {x.strip() for x in args.only.split(",") if x.strip()}
            base_cases = suite["cases"]
            suite["cases"] = lambda b=base_cases, w=want_ids: [c for c in b() if c["id"] in w]
        sdir = os.path.join(out_root, sname)
        os.makedirs(sdir, exist_ok=True)
        summaries = []
        for m in chosen:
            ep = core.load_endpoint(m)
            mdir = os.path.join(sdir, slug(m["id"]))
            print(f"\n=== {suite['TITLE']} :: {m['label']} ===")
            try:
                s = core.run_suite(ep, suite, mdir, stop_after=args.limit or None,
                                   repeat=max(1, args.repeat))
                summaries.append(s)
            except Exception as e:
                print(f"!! {m['id']} 失敗：{type(e).__name__}: {e}")
                summaries.append({
                    "suite": suite["SUITE_ID"], "suite_title": suite["TITLE"],
                    "model_id": m["id"], "model_label": m["label"], "n": 0,
                    "passed": 0, "accuracy": None, "wilson95": None,
                    "dimensions": [], "error": f"{type(e).__name__}: {e}",
                })
            with open(os.path.join(sdir, "run_meta.json"), "w", encoding="utf-8") as f:
                json.dump({"endpoint": m, "suite": suite["SUITE_ID"],
                           "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")},
                          f, ensure_ascii=False, indent=2)
        md = core.compare(summaries, sdir, suite["TITLE"])
        with open(os.path.join(sdir, "compare.md"), "w", encoding="utf-8") as f:
            f.write(md)
        index += [f"## {suite['TITLE']}", "", md.split("\n", 1)[1].strip(), ""]
        print(f"\n--- {suite['TITLE']} ---")
        print(md)

    with open(os.path.join(out_root, "index.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(index) + "\n")
    print(f"\n完成：{out_root}")


if __name__ == "__main__":
    main()
