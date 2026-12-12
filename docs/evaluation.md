# 評測工具

`eval/` 是一套可重複、可審計的本地模型評測工具。目標不是取代公開 benchmark，而是用同一套題目、同一個 checker、同樣的預算，回答「這個模型是否適合替換我現在的本機模型」。

---

## 1. 題庫

| 題庫 | 題數 | 用途 | 狀態 |
|---|---:|---|---|
| `debug`（debug-v1） | 40 | 除錯、逆向、系統、記憶體安全、構建、大型碼庫、Agent | 上一代基準 |
| `v3` | 53 | 推理、指令、工具、JSON、記憶、長文、代碼、商業、Agent | 廣度對照 |
| `v4` | 40 | 進階除錯、逆向、系統併發、C sanitizer、大型碼庫、Agent | **主要判讀** |

### 1.1 v4 配分

| 能力 | 題數 | 權重 | 判分 |
|---|---:|---:|---|
| 深度除錯 | 12 | 30% | Python 修復，真正跑單元測試 |
| 逆向工程 | 6 | 15% | 固定答案；asm / struct / IEEE-754 / protobuf / ELF / hash |
| 系統與併發 | 6 | 15% | JSON 根因 + 修法 + 驗證 |
| 記憶體與安全 | 5 | 15% | 3 題 gcc + ASAN/UBSAN 真編譯真執行；2 題概念 |
| 構建與工具鏈 | 3 | 8% | 關鍵概念 + 可操作指令 |
| 大型碼庫定位 | 3 | 9% | 1,200+ 行檔案找問題函數 + 根因 |
| 除錯 Agent | 5 | 8% | 單輪決策；同一 turn 可並行；防注入 |

預算：

- 非 Agent 題：8,192 tokens。
- 逆向 6 題：12,000 tokens。
- Agent：1,600 tokens。
- `temperature=0`、thinking 開、Agent `max_turns=1`。

### 1.2 debug-v1 配分

| 能力 | 題數 | 權重 |
|---|---:|---:|
| 程式除錯 | 12 | 30% |
| 逆向工程 | 6 | 15% |
| 系統 Bug | 5 | 15% |
| 構建與環境 | 5 | 10% |
| 記憶體與安全 | 5 | 15% |
| 大型碼庫定位 | 3 | 8% |
| 除錯 Agent | 4 | 7% |

### 1.3 v3 維度

`v3` 有 9 個維度，權重平均：

- 進階推理
- 指令遵循
- 工具調用
- JSON 結構化
- 多輪記憶
- 長上下文 / Lost-in-middle
- 代碼 pass@1
- 商業實用
- 多步 Agent

`v3_adapter.py` 把 `intelligence_eval_v3.py` 的 53 題包成 `eval_core` 題庫，並修正：

- tool_calls 的嵌套格式，避免工具名稱被讀成空白。
- 每題輸出上限，避免思考模式被 512–3072 的舊預算截斷。

---

## 2. 安裝與設定

```bash
cd everyone-api
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

建立 `eval/models.json`：

```bash
cd eval
cp models.example.json models.json
```

範例：

```json
{
  "models": [
    {
      "id": "your-model",
      "label": "Your Model",
      "base_url": "http://127.0.0.1:8000/v1",
      "model": "your-model",
      "api_key": "",
      "thinking": true,
      "enabled": true,
      "timeout": 900
    }
  ]
}
```

| 欄位 | 說明 |
|---|---|
| `id` | 本地識別名稱，輸出目錄會用它 |
| `label` | 報告顯示名稱 |
| `base_url` | **要包含 `/v1`**，例如 `http://127.0.0.1:8000/v1` |
| `model` | 後端 `/v1/models` 回報的模型 ID |
| `api_key` | 後端 Key；沒有就留空 |
| `thinking` | 是否送出 thinking 參數（依後端支援而定） |
| `enabled` | `false` 時 `--models all` 會跳過 |
| `timeout` | 單題讀取 timeout，預設 900 秒 |

> `models.json` 已列入 `.gitignore`，避免把真實 Key 提交。`models.example.json` 才是公開範本。

### 2.1 自動探索模型

```bash
python3 eval_multi.py --discover http://127.0.0.1:8000/v1
```

這會讀取後端 `/v1/models`，把未登記的模型加入 `models.json`。完成後仍請人工確認 `thinking`、`timeout` 與 `api_key`。

---

## 3. 執行評測

```bash
# 看已登記模型
python3 eval_multi.py --list

# 只跑 5 題熱身
python3 eval_multi.py --models your-model --suite v4 --limit 5

# 完整 v4（主要判讀）
python3 eval_multi.py --models your-model --suite v4

# v4 + debug-v1
python3 eval_multi.py --models your-model --suite v4,debug

# 兩個模型並排
python3 eval_multi.py --models your-model,other-model --suite v4

# 只跑指定題號
python3 eval_multi.py --models your-model --suite v4 --only v4_dp_01,v4_dp_02

# 每題重跑 2 次，全部通過才算過
python3 eval_multi.py --models your-model --suite v4 --repeat 2

# 只顯示將要跑的組合，不呼叫模型
python3 eval_multi.py --models your-model --suite v4 --dry
```

輸出：

```text
runs/multi_YYYYMMDD_HHMMSS/
├── v4/
│   ├── your-model/
│   │   ├── raw.jsonl
│   │   └── summary.json
│   ├── other-model/
│   │   ├── raw.jsonl
│   │   └── summary.json
│   └── compare.md
└── index.md
```

- `raw.jsonl`：逐題回答、耗時、token、finish_reason、checker 結果。
- `summary.json`：總分、加權、Wilson、分項、TTFT、decode 速度。
- `compare.md`：同一題庫的橫向對比；未跑模型顯示 `TBD`。

---

## 4. 評分規則

### 4.1 加權分

```text
加權分 = Σ(維度權重 × 維度答對率) / Σ權重
```

未測維度不計。總分同時給 Wilson 95% 區間，提醒題數少的不確定性。

### 4.2 未測 = TBD，不是 0

- 未跑的模型在對比表顯示 `TBD（未測）`。
- 不把未測模型放入排名。
- 不把未測格子填 `0`，因為 `0` 會被誤讀成「跑過但全錯」。

### 4.3 程式題真正執行

- 從模型回答抽出 Python code block。
- 用 `subprocess` 真正跑單元測試。
- 全過才 1 分；錯一個邊界就 0 分。
- C 題用 gcc + ASAN/UBSAN 真編譯真執行。

### 4.4 截斷（finish_reason=length）

如果 `finish_reason=length` 且 `completion_tokens` 接近上限、content 為空：

1. 如實記錄在 `raw.jsonl`。
2. 用相同題目、相同 checker、較大預算重測（例如 16,384）。
3. 報告同時列「標準預算」與「16K 能力」。
4. 若 16K 仍然只有 reasoning、0 content，這是模型真實的過度思考問題，不可只用「加預算」解釋。

### 4.5 checker 人工複核

若模型答案正確，但 checker 因同義詞漏判：

1. 只修改 checker 的同義詞，不重跑模型。
2. 用同一份 `raw.jsonl` 重套 checker，輸出 `audit.json`。
3. `audit.json` 記錄每題 `before` / `after` 與理由。
4. 報告同時保留原始 `summary.json` 與複核後分數。
5. 不得為了分數放寬預算或重跑模型。

指令：

```bash
python3 audit_v4.py runs/<run>/v4/your-model
```

> `audit_v4.py` 只適用 v4。其他題庫請用對應 checker 或自行撰寫 audit。

---

## 5. 16K 重測

`retest_v4.py` 只重測 `finish_reason=length` 的題目：

```bash
python3 retest_v4.py \
  runs/<run>/v4/your-model \
  http://127.0.0.1:8000/v1 \
  your-model
```

輸出 `retest16k.json`，內容包含每題的 16K 用量、耗時、是否通過。`fill_report.py` 會讀取它，計入「16K 能力」。

重測時請注意：

- 只重測被標準預算截斷的題目，不要重跑全部。
- 保留原始 `raw.jsonl` 與 `summary.json`。
- 若重測仍然 `finish_reason=length` 且 0 content，記錄為未通過。
- 不要用重測結果覆蓋標準分數；兩個數字要並列。

---

## 6. 讀取數字

```bash
python3 metrics.py runs/<run>/v4/your-model
```

會印出：

- 總分、加權、Wilson。
- TTFT p50 / p95。
- 延遲 p50 / p95 / 最大。
- decode tok/s。
- completion token 中位數 / 平均 / p95。
- reasoning 佔比。
- 截斷題數。

報告數字應由 `metrics.py` 或 `fill_report.py` 產生，不要手動抄。

---

## 7. 速度基準

`speed_bench_v2.py` 量的是「等第一個字」與「開始後出字」，不是只看總時間。

```bash
export BENCH_BASE="http://127.0.0.1:8000"
export BENCH_MODEL="your-model"
export BENCH_OUT="speed_runs"
export BENCH_REPEATS=3
python3 speed_bench_v2.py
```

預設：

- 7 種工作場景 × 6 種輸出長度（512 / 1024 / 2048 / 4096 / 8192 / 16384）× 3 次 = 126 個請求。
- `temperature=0`、`ignore_eos=true`。
- 直接呼叫後端，不經代理，避免代理開銷。
- 每完成一格即寫入 CSV，中斷可續跑。

輸出：

- `raw_long.csv`：每個請求一行。
- `summary.csv`：每格平均。
- `meta.json`：版本、開始／結束時間、參數。

若後端有 vLLM 的 `spec_decode` counters，會用 `/metrics` 前後差值計 MTP；沒有則留空。

---

## 8. 產生報告

```bash
cd report
python3 fill_report.py \
  ../eval/runs/<run>/v4/your-model \
  index.template.html \
  output.html \
  "my-v4-run"
```

`fill_report.py` 會：

- 讀 `raw.jsonl`、`summary.json`。
- 若有 `audit.json`，套用 checker 複核結果。
- 若有 `retest16k.json`，計入 16K 能力。
- 填入 `index.template.html` 的 `{{...}}` 佔位符。
- 輸出深色 HTML。

報告模板內的 `YOUR_SERVER_HOST`、`YOUR_TAILSCALE_HOST` 請改成你的實際位址；若只是公開範例，保留佔位符即可。

---

## 9. 報告原則

- 只用真實本地數據；不抄網上 benchmark 分數。
- v4 為主要判讀；debug-v1 與 v3 作對照。
- 未測寫 `TBD（未測）`，不可填 `0`。
- 分數同時給樣本數與 Wilson 區間。
- 解釋 p50 / p95 / TTFT / token / TBD 的意思，不要只丟數字。
- 已知限制要寫出來，例如題數少、checker 盲點、reasoning 佔比高、長文很慢。
- 報告深色主題；表格同時有智力與速度。

---

## 10. 已知限制

- 題數少：每個維度 n=3–12，Wilson 區間很寬，不能說「保證 85 分」。
- checker 仍可能有同義詞假陰性；本次 Qwen 案例有 2 題，已用 `audit.json` 公開前後對照。
-  Reasoning token 可能佔 90% 以上；難題的正確答案可能很慢、很貴。
- `v3` 對某些模型可能飽和；飽和時應設計更難的題目，而不是宣布無敵。
- 速度數據受 GPU、vLLM 版本、MTP、批次大小影響；不可直接與其他機器比較。
- 長文件測試不是全窗口極限測試；128K 實際 prompt 可能只佔模型上限的一部分。

範例結果與判讀見 [`case-study-qwen38.md`](case-study-qwen38.md)。
