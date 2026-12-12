# 踩坑與排查

這份清單整理自真實部署與評測過程。每一項都包含「現象 → 原因 → 處理」。

---

## 1. 代理與認證

### 1.1 朋友一直收到 401

**現象**：`401 invalid_api_key`，但 Key 看起來正確。

**原因**：

- `Authorization` 沒有用 `Bearer ` 前綴，或多了引號。
- Key 被更換或朋友被刪除。
- 朋友把後端 Key 當成代理 Key。
- 後端有 `--api-key`，但 console 沒有填 Backend Key；這時是上游回 401，不是代理。

**處理**：

```bash
# 確認代理 Key
curl -s http://YOUR_SERVER_HOST:8002/v1/models \
  -H "Authorization: Bearer sk-tc-..." | python3 -m json.tool

# 確認後端 Key
curl -s http://127.0.0.1:8000/v1/models \
  -H "Authorization: Bearer $BACKEND_API_KEY"
```

若代理回 200、後端回 401，問題在 Backend Key；若代理回 401，問題在朋友 Key。

### 1.2 後端 Key 留空儲存後，舊 Key 還在

**現象**：把「後端 API Key」清空後儲存，但請求仍然帶舊 Key。

**原因**：欄位是 password 式，留空代表「保留現有」，不是清除。

**處理**：勾選「清除已儲存的 Backend Key」，再儲存。

### 1.3 朋友看到 `model_not_found`

**原因**：

- 朋友填的是後端真正的模型 ID，不是 console 的公開 ID。
- 模型尚未啟用。
- 模型被刪除。

**處理**：

```bash
curl -s http://YOUR_SERVER_HOST:8002/v1/models \
  -H "Authorization: Bearer sk-tc-..." | python3 -m json.tool
```

用回傳的 `id` 作為 `model`。若後端 ID 與公開 ID 不同，請在模型設定填 `served_model`。

---

## 2. 串流與計費

### 2.1 串流有回覆，但用量是 0

**現象**：朋友用了很多次，`usage_period` 仍然是 0。

**原因**：

- 後端沒有回 `usage`。
- 後端不支援 `stream_options.include_usage`。
- 朋友直連後端，沒有經代理。
- 只呼叫 `/v1/models`，這不計費。

**處理**：

- 代理已強制對串流請求加入 `stream_options.include_usage=true`；請確認後端支援。
- 看 `usage_log` 是否有該次請求；若沒有，代表沒有經代理。
- 用非串流測試一次，確認後端回傳 JSON 有 `usage`。

### 2.2 串流在 Nginx 後面變成一次爆出來

**原因**：Nginx 預設 buffering。

**處理**：

```nginx
proxy_buffering off;
proxy_read_timeout 900s;
proxy_send_timeout 900s;
```

### 2.3 長題 502 / 504

**原因**：代理到後端的 timeout 是 `(15, 900)` 秒；Nginx 或後端更短。

**處理**：

- 加大 Nginx `proxy_read_timeout`。
- 確認 vLLM 沒有被其他 timeout 中斷。
- 長題先在 client 設 `timeout=600` 或更大。

---

## 3. 配額與重置

### 3.1 改了重置日，本期用量變成 0

**現象**：把朋友的 `reset_day` 從 11 改成 13，看板本期用量突然變 0。

**原因**：週期 key 是「本期開始日」`YYYY-MM-DD`。改重置日會即時重新計算本期；如果新週期還沒開始，本期就是新週期的 0。

**處理**：

- 這是刻意行為，不是資料遺失。
- 舊 `usage_period` / `usage_log` 仍在 DB。
- 若只是要補救，請把重置日改回原值，或直接用「重設本期」與朋友對帳。

### 3.2 429 的 `reset_ts` 不是 1 日 00:00

**原因**：每位朋友可以有自己的重置日與時間。

**處理**：看 429 JSON 的 `reset_ts` 或回應 header `X-Quota-Reset`；那是真正的下期重置時間。

### 3.3 已經 100%，但請求仍然成功

**原因**：配額只在請求開始前檢查；已在跑的長請求不會被中斷。

**處理**：

- 這是預期行為，避免切斷進行中的回答。
- 下一個請求才會被擋。
- 若需要嚴格硬上限，必須在後端或代理層做 in-flight 計量，難度較高。

### 3.4 朋友直連後端，配額算不到

**原因**：全機 metrics 只看到總量，不知道是誰用的。

**處理**：

- 後端加 `--api-key`，Key 只給代理。
- 防火牆只允許代理主機連後端。
- 不要給朋友後端位址。
- 若朋友已經知道，請更換後端 Key 並封鎖來源。

### 3.5 舊 `YYYY-MM` 資料不見了

**原因**：舊 period key 會遷移成 `YYYY-MM-01`。

**處理**：用 `sqlite3` 檢查：

```bash
sqlite3 token_dash.db \
  "SELECT period, COUNT(*) FROM usage_log GROUP BY period ORDER BY period;"
```

---

## 4. 評測與 checker

### 4.1 模型答案正確，但 checker 判錯

**現象**：人工看 `raw.jsonl` 覺得答案對，`summary.json` 卻算錯。

**原因**：checker 只收特定同義詞，模型用了另一種說法。

**處理**：

1. 只修改 checker 的同義詞，不重跑模型。
2. 用同一份 `raw.jsonl` 重套：

   ```bash
   python3 audit_v4.py runs/<run>/v4/your-model
   ```

3. 檢查 `audit.json` 的 `before` / `after`。
4. 報告同時列原始與複核後分數。
5. 不得為了分數放寬預算或重跑模型。

### 4.2 8K 預算下 6 題交白卷

**現象**：`finish_reason=length`、`content` 為空、completion tokens 用盡。

**原因**：模型把預算全用在 reasoning。

**處理**：

- 只重測被截斷的題目，使用 16,384。
- 保留原始失敗紀錄。
- 若 16K 仍然 0 content，記錄為真實的過度思考，不要說「只是預算不足」。
- 在報告中同時列「標準預算」與「16K 能力」。

### 4.3 v3 工具名稱是空白

**原因**：`v3_adapter.py` 早期版本把 tool_calls 的嵌套格式轉錯，checker 讀不到 `function.name`。

**處理**：

- 使用已修正的 `v3_adapter.py`。
- 先跑 4 題 smoke，確認 tool_calls 名稱不為空。
- 再跑完整 v3。

### 4.4 v3 分數突然大幅下降

**原因**：

- adapter 把每題上限固定在 512–3072，thinking 被截斷。
- 使用舊 run 或舊 checker。
- 模型真的變差（較少見）。

**處理**：

- 確認 `max_tokens` 已提高到 8,192。
- 看 `finish_reason` 與 `completion_tokens`。
- 用同一份 `models.json` 重跑 clean run，不要沿用壞掉的 run。

### 4.5 報告數字與 `summary.json` 不一致

**原因**：

- 手動改了報告。
- `audit.json` 套用後沒有重算。
- `retest16k.json` 沒有被 `fill_report.py` 讀到。

**處理**：

- 報告只從 `fill_report.py` 產生。
- 檢查 `audit.json` 與 `retest16k.json` 是否在正確的 run 目錄。
- 不要手動改 HTML 內的數字。

---

## 5. 看板與 metrics

### 5.1 看板全機數字是 0，但代理有流量

**原因**：

- 後端沒有 `/metrics`。
- `/metrics` 需要 Key，但沒有帶。
- 後端重啟，counter 從 0 開始。
- sampler 抓錯 `base_url`（例如加了 `/v1`）。

**處理**：

```bash
curl -s http://127.0.0.1:8000/metrics | head
```

- console 的模型 Base URL 不要加 `/v1`。
- 若後端有 Key，設定 Backend Key。
- `/healthz` 看 `models_up` 與 `error`。

### 5.2 看板數字突然變小

**原因**：後端重啟，Prometheus counter 歸零。sampler 會把差值當成新一輪由 0 起算。

**處理**：這是預期行為；看板區間數字是差值，不是終身累計。

### 5.3 看板打不開

**原因**：

- 服務沒起。
- 8002 被佔用。
- 防火牆 / Tailscale 沒開。
- Nginx 設定錯誤。

**處理**：

```bash
sudo systemctl status everyone-api-token --no-pager
sudo journalctl -u everyone-api-token -n 100 --no-pager
curl -v http://127.0.0.1:8002/healthz
```

---

## 6. Telegram

### 6.1 測試訊息失敗

**原因**：

- Bot Token 錯。
- Chat ID 錯。
- 朋友沒有先按 Start。
- 網路不能連 `api.telegram.org`。

**處理**：

- 用 `@userinfobot` 確認 Chat ID。
- 朋友先對 Bot 按 Start。
- 檢查主機對外網路與 DNS。
- 看 console log 的 Telegram 錯誤。

### 6.2 管理員收到，朋友沒收到

**原因**：朋友沒有填 `tg_chat_id`，或沒有按 Start。

**處理**：在朋友編輯頁補 Chat ID；請朋友先按 Start。

### 6.3 同一期收到很多次警報

**原因**：`alerts` 表會記錄已發送狀態；若 DB 被重設或 period 改變，可能重發。

**處理**：確認沒有改重置日；必要時看 `alerts` 表。正常同一期只發一次 80% 與一次 100%。

---

## 7. 部署與資料

### 7.1 8002 是 Docker 還是 systemd？

本專案的 console 是 **Python process**，可以是 systemd，也可以是 Docker。判斷方式：

```bash
sudo ss -ltnp | grep 8002
```

- `python3` → systemd / 直接執行。
- `docker-proxy` → Docker。

不要假設 8002 一定是 Docker；端口衝突時先看 process。

### 7.2 重啟後 DB 與管理員 Token 不見

**原因**：

- Docker 沒有掛 volume。
- `TOKEN_CONSOLE_DATA_DIR` 指向臨時目錄。
- 容器檔案系統被重建。

**處理**：

- 掛載持久 volume 到 `/data`。
- 設定 `TOKEN_CONSOLE_DATA_DIR=/data`。
- 備份 `admin_token.txt` 與 DB。

### 7.3 SQLite 備份損壞

**原因**：直接複製 WAL 模式的 `.db`，沒有 copy `.db-wal` / `.db-shm`。

**處理**：

```bash
sqlite3 token_dash.db ".backup '/backup/token_dash.db'"
```

或先停服務再複製三個檔案。

### 7.4 系統時間 / 時區不對

**原因**：配額以 HKT 計算，但主機時區是 UTC。

**處理**：

- 程式內固定 `TZ = UTC+8`，不需要主機時區是 HKT。
- 但 systemd / Nginx / log 的時間可能是 UTC；看 log 時要注意。
- 若你要改成其他時區，需修改程式與文件，目前沒有環境變數。

---

## 8. 安全

### 8.1 把 `admin_token.txt` 或 DB 推上 Git

**處理**：

1. 立即更換管理員 Token、朋友 Key、後端 Key、Telegram Token。
2. 從 Git 歷史移除檔案（`git filter-repo` 或 BFG）。
3. 強制 push，並通知所有協作者重新 clone。
4. 檢查 GitHub secret scanning 與快取。

**預防**：

- `.gitignore` 已包含常見敏感檔。
- 提交前跑 secret scan。
- 不要把 production 目錄整個 `git add`。

### 8.2 把看板直接開到公網

**風險**：管理員 Token 被暴力破解、XSS、沒有 TLS、朋友 Key 外洩。

**處理**：

- 放在 Tailscale / VPN 後面。
- 或 Nginx + TLS + 基本認證 + 速率限制。
- 不要把後端與看板放在同一個公開網域而沒有保護。

### 8.3 朋友 Key 外洩

**處理**：

1. 看板 → 該朋友 → 更換 API Key。
2. 舊 Key 立即失效。
3. 檢查 `usage_log` 是否有異常請求。
4. 必要時刪除朋友並重建。

---

## 9. 快速排查順序

1. `systemctl status` / `journalctl`：服務是否活著。
2. `curl /healthz`：console 與模型健康。
3. `curl` 後端 `/v1/models`：後端是否活著。
4. `curl` 代理 `/v1/models`：朋友 Key 是否有效。
5. 看 `models` 表：`base_url`、`served_model`、`enabled`。
6. 看 `usage_log`：請求是否有進代理。
7. 看 `usage_period` / `friend_model_quota`：配額是否真的用完。
8. 看 `raw.jsonl`：評測失敗是模型還是 checker。
9. 看 `summary.json` / `audit.json` / `retest16k.json`：報告數字來源。
