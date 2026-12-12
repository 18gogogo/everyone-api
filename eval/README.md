# 評測工具

同一套題庫，可跑任何 OpenAI 相容端點。完整說明見 [`../docs/evaluation.md`](../docs/evaluation.md)。

## 題庫

| 名稱 | 題數 | 用途 |
|---|---:|---|
| `debug` | 40 | 除錯 / 逆向 / 系統 / 記憶體安全 / 構建 / 大型碼庫 / Agent |
| `v3` | 53 | 推理 / 指令 / 工具 / JSON / 記憶 / 長文 / 代碼 / 商業 / Agent |
| `v4` | 40 | 進階除錯，主要判讀 |

## 快速開始

```bash
cd eval
cp models.example.json models.json
# 編輯 models.json：base_url 要含 /v1

python3 eval_multi.py --list
python3 eval_multi.py --models your-model --suite v4 --limit 5
python3 eval_multi.py --models your-model --suite v4
python3 metrics.py runs/<run>/v4/your-model
```

## 輸出

```text
runs/multi_YYYYMMDD_HHMMSS/
├── v4/
│   ├── your-model/
│   │   ├── raw.jsonl
│   │   └── summary.json
│   └── compare.md
└── index.md
```

- `raw.jsonl`：逐題回答、耗時、token、finish_reason、checker 結果。
- `summary.json`：總分、加權、Wilson、分項、速度。
- `compare.md`：橫向對比；未跑模型顯示 `TBD`。

## 規則

- 未測寫 `TBD（未測）`，不可填 `0`。
- 程式題真正跑單元測試。
- `finish_reason=length` 如實記錄；必要時用 16K 重測。
- checker 同義詞修正只重套同一份 `raw.jsonl`，輸出 `audit.json`。
- 報告數字只從 `summary.json` / `raw.jsonl` 產生。

## 常用指令

```bash
# 只跑指定題
python3 eval_multi.py --models your-model --suite v4 --only v4_dp_01,v4_dp_02

# 每題重跑 2 次
python3 eval_multi.py --models your-model --suite v4 --repeat 2

# 只顯示組合
python3 eval_multi.py --models your-model --suite v4 --dry

# checker 複核
python3 audit_v4.py runs/<run>/v4/your-model

# 16K 重測
python3 retest_v4.py runs/<run>/v4/your-model \
  http://127.0.0.1:8000/v1 your-model
```

## 速度

```bash
export BENCH_BASE="http://127.0.0.1:8000"
export BENCH_MODEL="your-model"
python3 speed_bench_v2.py
```

輸出 `raw_long.csv`、`summary.csv`、`meta.json`。

## 注意

- `models.json` 已列入 `.gitignore`；不要提交真實 Key。
- `raw.jsonl` 可能含完整 prompt / 回答，公開前要先去識別化。
- 題數少，請同時看 Wilson 區間，不要只看總分。
