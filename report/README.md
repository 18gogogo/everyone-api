# 報告模板

`index.template.html` 是深色報告模板，`fill_report.py` 會把真實 run 的數字填入 `{{...}}` 佔位符。

## 檔案

| 檔案 | 用途 |
|---|---|
| `index.template.html` | 深色 HTML 模板 |
| `fill_report.py` | 讀 `summary.json` / `raw.jsonl` / `audit.json` / `retest16k.json`，輸出 HTML |
| `example-qwen38.html` | Qwen3.8-27B 範例報告 |

## 使用

```bash
cd report
python3 fill_report.py \
  ../eval/runs/<run>/v4/your-model \
  index.template.html \
  output.html \
  "my-v4-run"
```

`run_dir` 必須包含：

- `raw.jsonl`
- `summary.json`

選填：

- `audit.json`：checker 人工複核結果。
- `retest16k.json`：16K 重測結果。

## 模板佔位符

模板內有 `{{V4_PASSED}}`、`{{V4_WEIGHTED}}`、`{{V4_RUN}}`、`{{V4_DIM_ROWS}}` 等。`fill_report.py` 會自動替換；若出現 `WARNING unresolved`，代表有佔位符沒有對應資料，請檢查 run 目錄。

## 原則

- 只用真實本地數據。
- 未測寫 `TBD（未測）`，不可填 `0`。
- v4 為主要判讀；debug-v1 與 v3 作對照。
- 同時列原始分數與 checker 複核後分數。
- 報告深色主題；表格同時有智力與速度。
- 公開前移除真實 IP、路徑、朋友資料與 raw prompt。

## 範例

[`example-qwen38.html`](example-qwen38.html) 是用 Qwen3.8-27B 的真實 v4 run 產生的去識別化範例。裡面的 `YOUR_SERVER_HOST`、`YOUR_TAILSCALE_HOST` 是佔位符，請換成你的環境。
