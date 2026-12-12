# 架構與資料流

本文說明 `everyone-api` 的元件、請求流程、資料表與配額週期。實際部署步驟見 [`deploy.md`](deploy.md)。

---

## 1. 元件總覽

```mermaid
flowchart TB
  subgraph Clients["使用者"]
    F["朋友 Client<br/>OpenAI SDK / Chatbox / 自寫程式"]
    A["管理員瀏覽器"]
  end

  subgraph Proxy["代理主機"]
    P["token_dash.py<br/>HTTP server :8002"]
    S["背景 sampler<br/>每 10 秒"]
    DB[("SQLite<br/>token_dash.db")]
    UI["dashboard.html<br/>深色單頁"]
  end

  subgraph Backend["模型後端"]
    B["OpenAI 相容 API<br/>:8000"]
    M["Prometheus /metrics"]
  end

  F -->|"Bearer sk-tc-..."| P
  A -->|"X-Admin-Token"| P
  P --> UI
  P -->|"轉發 /v1/*"| B
  S -->|"GET /metrics"| M
  S --> DB
  P --> DB
  P -.->|"80% / 100%"| T["Telegram Bot"]
```

| 元件 | 責任 |
|---|---|
| `token_dash.py` | 代理、配額檢查、管理 API、Telegram、metrics 取樣、SQLite |
| `dashboard.html` | 管理員登入、KPI、朋友表、模型後端、最近請求、設定 |
| SQLite | 模型、朋友、配額、用量、警報、設定、metrics 快照 |
| 模型後端 | 真正產生 token；任何 OpenAI 相容端點都可以 |
| Telegram Bot | 管理員與朋友的通知通道（選填） |

代理與看板是同一個 process，不是兩個服務；只有靜態報告網站在另一個 process（例如 `python -m http.server`）。

---

## 2. 朋友請求流程

```text
朋友 Client
  │  POST /v1/chat/completions
  │  Authorization: Bearer sk-tc-...
  ▼
token_dash.py
  1. 用 friends.api_key 找朋友；找不到 → 401 invalid_api_key
  2. 朋友被停用 → 403 account_disabled
  3. 用 body.model 找 models.key；找不到／未啟用 → 404 model_not_found
  4. 檢查 usage_period.used_tokens 對 friends.quota
  5. 檢查 friend_model_quota 對該模型
  6. 超額 → 429 insufficient_quota，附 scope / period / reset_ts
  7. 把 body.model 換成 served_model（若有設定）
  8. 轉發到 model.base_url + /v1/chat/completions
  9. 串流原樣回傳；同時解析 SSE usage
 10. 寫入 usage_log、usage_period、usage_period_model
 11. 回傳 X-Quota-* headers
```

### 2.1 認證層次

| 層次 | Key | 用途 |
|---|---|---|
| 朋友 → 代理 | `sk-tc-...` | 識別朋友、計費、配額 |
| 代理 → 後端 | 模型專屬 `api_key` 或全域 `backend_api_key` | 通過後端認證 |
| 管理員 → 看板 | `admin_token.txt` 內的 Token | 管理 API 與設定 |

朋友永遠不會看到後端 Key。管理員 Token 也可以當作代理 Key 使用，但只建議在測試時這樣做。

### 2.2 串流與用量

代理會對串流請求強制加入：

```json
{
  "stream_options": {
    "include_usage": true
  }
}
```

這樣後端才會在 SSE 最後送出 `usage`。若後端不支援 `stream_options` 或沒有回 `usage`，代理仍會轉發內容，但該次請求可能以 0 token 計費。這是後端相容性問題，不是代理可以自行推算的。

### 2.3 超額行為

- 配額在**每個請求開始前**檢查。
- 已達上限 → 回 `429`，不再轉發。
- 已在進行中的長請求不會被中斷；因此用量可能略超過上限，下一個請求才會被擋。
- `429` 的 JSON 會包含：

```json
{
  "error": {
    "message": "本期總配額已用完（...）。下期 ... HKT 自動重置，或請管理員加額。",
    "type": "insufficient_quota",
    "code": "insufficient_quota",
    "scope": "overall",
    "used": 1000000,
    "quota": 1000000,
    "period": "2026-12-01",
    "reset_ts": 1767196800,
    "model": "your-model"
  }
}
```

成功回應會帶：

- `X-Quota-Limit`
- `X-Quota-Used`
- `X-Quota-Reset`
- `X-Model`
- 若該模型有另設配額：`X-Model-Quota-Limit`、`X-Model-Quota-Used`

---

## 3. 配額週期

### 3.1 為什麼不是日曆月

朋友不一定在每月 1 日加入。若全部用日曆月，對帳與「加入後第一個月」都會很麻煩，因此本專案讓每位朋友有自己的：

- `reset_day`：1–28。
- `reset_hour`：0–23（HKT）。

限制在 1–28 是為了避免 2 月沒有 29–31 日的問題。若朋友在 29–31 日加入，建議設 28 日或 1 日。

### 3.2 週期 key

週期 key 是「本期開始日」，格式 `YYYY-MM-DD`，不是 `YYYY-MM`。

例子（HKT）：

| 現在時間 | reset_day | reset_hour | 本期開始 | 下期開始 |
|---|---:|---:|---|---|
| 2026-12-11 10:00 | 11 | 0 | 2026-12-11 | 2027-01-11 00:00 |
| 2026-12-11 10:00 | 15 | 18 | 2026-11-15 | 2026-12-15 18:00 |
| 2026-12-31 23:00 | 1 | 0 | 2026-12-01 | 2027-01-01 00:00 |
| 2027-01-01 00:00 | 1 | 0 | 2027-01-01 | 2027-02-01 00:00 |

### 3.3 改重置日

更改某位朋友的 `reset_day` 或 `reset_hour` 會即時重新計算本期。若新週期還沒開始，看板上的「本期用量」可能暫時顯示 0；舊 `usage_period` 紀錄仍保留在資料庫，不會被刪除。

這是刻意的取捨：管理員改週期後，應該看到新週期從 0 開始，而不是把舊週期的用量帶進新週期。

### 3.4 舊資料遷移

舊版本的 `YYYY-MM` period key 會在啟動時補成 `YYYY-MM-01`。`usage_period`、`usage_period_model`、`usage_log`、`alerts` 都會處理。

---

## 4. 全機 metrics 取樣

背景 sampler 每 10 秒對每個**已啟用**模型執行：

```http
GET {base_url}/metrics
```

若後端有設定 Key，會帶 `Authorization: Bearer ...`。

解析的 vLLM 指標包括：

- `vllm:prompt_tokens_total`
- `vllm:generation_tokens_total`
- `vllm:request_success_total{finished_reason=...}`
- `vllm:num_requests_running`
- `vllm:num_requests_waiting`
- `vllm:kv_cache_usage_perc`
- `vllm:prefix_cache_queries_total` / `hits_total`
- `vllm:spec_decode_num_draft_tokens_total` / `accepted_tokens_total`
- `vllm:time_to_first_token_seconds_bucket`
- `vllm:e2e_request_latency_seconds_bucket`

寫入 `samples` 表，每個模型每個時間點一列。

看板的區間數字是「窗口內第一筆與最後一筆的差值」；TTFT / e2e 用 histogram bucket 內插計算 p50 / p95。若後端重啟造成 counter 變小，差值會當成新一輪由 0 起算。

### 4.1 沒有 `/metrics` 的後端

Ollama、LM Studio、雲端 API 通常沒有 vLLM 格式的 `/metrics`。這時：

- 代理、朋友配額、逐朋友用量仍正常。
- 看板的全機 token、TTFT、KV cache 圖表會是空的或顯示錯誤。
- `/healthz` 會顯示該模型 `up: false`，但不影響代理請求。

若只需要逐朋友計費，這樣仍然可用；若需要全機監控，請使用有 Prometheus metrics 的後端。

---

## 5. SQLite 資料表

| 表 | 內容 |
|---|---|
| `models` | 模型後端：`key`、`label`、`base_url`、`api_key`、`served_model`、`context`、`note`、`enabled` |
| `friends` | 朋友：`name`、`api_key`、`quota`、`enabled`、`reset_day`、`reset_hour`、`tg_chat_id` |
| `friend_model_quota` | 朋友 × 模型配額 |
| `usage_period` | 朋友每期總量：prompt / completion / requests |
| `usage_period_model` | 朋友 × 模型每期量 |
| `usage_log` | 每次代理請求明細：時間、朋友、模型、token、延遲、TTFT、狀態、client IP |
| `samples` | 每 10 秒 metrics 快照 |
| `settings` | 管理員 Token、Telegram、Backend Key、warn %、enforce、預設重置 |
| `alerts` | 80% / 100% 警報紀錄 |

### 5.1 保留期限

`RETENTION_DAYS = 120`。每小時執行一次 prune，刪除超過 120 天的 `samples` 與 `usage_log`。`usage_period` / `usage_period_model` 的彙總資料不會因 prune 而消失。

### 5.2 備份

SQLite 使用 WAL 模式。備份時不要只複製 `.db` 檔案；建議：

```bash
sqlite3 token_dash.db ".backup '/backup/token_dash-$(date +%F).db'"
```

或先停止服務再複製 `.db`、`.db-wal`、`.db-shm` 三個檔案。備份含朋友 Key 與後端 Key，必須加密保存。

---

## 6. 模型路由

### 6.1 公開 ID 與 served model

| 欄位 | 朋友看到 | 用途 |
|---|---|---|
| `key` | 是（`/v1/models` 的 `id`） | 朋友在 client 填的 `model` |
| `served_model` | 否 | 送給後端的真正模型 ID |
| `base_url` | 否 | 後端位址 |
| `api_key` | 否 | 後端 Key |

若 `served_model` 留空，代理會送 `key`。若後端的模型 ID 與公開 ID 不同，必須填 `served_model`。

### 6.2 後端 Key fallback

```text
模型專屬 api_key
  └─ 有值 → 使用
  └─ 空 → 全域 backend_api_key
          └─ 有值 → 使用
          └─ 空 → 不送 Authorization
```

「留空儲存」代表保留舊值；要真正清除，必須勾選「清除已儲存的 Backend Key」再儲存。

### 6.3 同一個後端只能啟用一次

為避免重複採樣與重複計費，同一個 `base_url` 不建議同時啟用多個模型登記。若要在同一個後端上開放多個模型 ID，請確認後端真的支援多模型，並了解 sampler 會對同一個 `/metrics` 取樣多次。

---

## 7. 報告管線

```text
eval_multi.py
  ├─ runs/<時間>/v4/<model>/raw.jsonl
  ├─ runs/<時間>/v4/<model>/summary.json
  ├─ runs/<時間>/v4/compare.md
  └─ runs/<時間>/index.md
          │
          ▼
fill_report.py
  ├─ 讀 raw.jsonl、summary.json
  ├─ 若有 audit.json，套用 checker 複核結果
  ├─ 若有 retest16k.json，計入 16K 能力
  └─ 輸出 report/index.html
```

報告數字必須來自 `summary.json` / `raw.jsonl`，不可手動填寫。未測的格子保留 `TBD（未測）`，不可填 `0`。

---

## 8. 時間與時區

- 配額週期、重置時間、Telegram 訊息、看板的「今日」都以 **HKT（UTC+8）** 計算。
- 香港沒有日光節約時間，因此固定偏移是安全的。
- 若你要部署到其他時區，需修改 `token_dash.py` 的 `TZ` 與相關文字；目前版本沒有提供時區環境變數。

---

## 9. 已知限制

- 不是多租戶 SaaS：沒有組織、角色、審計日誌、速率限制、配額共享。
- 朋友 Key 以明文存在 SQLite；這是為了讓管理員再次查看與發放。資料庫權限必須嚴格限制。
- 管理員 Token 存在 SQLite 與 `admin_token.txt`；兩者都要視為密碼。
- 代理只對 `/v1/chat/completions` 的 200 回應計費；其他端點會記 log，但不一定有 usage。
- 若後端不回 `usage`，無法準確計費。
- 看板沒有內建 TLS；請用反向代理或 VPN。
- 單一 process 的 SQLite 適合小型團隊；大量併發寫入時應改用 PostgreSQL 或外部計費服務。
