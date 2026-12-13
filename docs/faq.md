# 常見問題（FAQ）

## 基本

### 這個專案和一般 OpenAI 代理有什麼不同？

它除了轉發請求，還會：

- 用逐朋友 Key 識別使用者。
- 按朋友、按模型累計 token。
- 檢查月配額與逐模型配額。
- 在超額時回 `429`，並告訴朋友下一次重置時間。
- 提供深色看板、CSV、Telegram 警報。

### 一定要用 vLLM 嗎？

不一定。任何 OpenAI 相容端點都可以代理，例如 Ollama、LM Studio、雲端 API。

但「全機 metrics」是 vLLM / Prometheus 格式；若後端沒有 `/metrics`，代理與逐朋友配額仍可用，只是全機圖表會空白。

### 可以在 Windows 上跑嗎？

可以。安裝 Python 3.10+，用 PowerShell 建立虛擬環境：

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python token-console\token_dash.py
```

Linux + systemd 更適合 24×7 生產環境。

### 一定要 Docker 嗎？

不用。本專案的 console 是單一 Python process，可以直接用 systemd 或手動執行。Docker 只是其中一種部署方式。

---

## 設定

### 後端 Base URL 要不要加 `/v1`？

- console 的「模型後端 → 後端 Base URL」：**不要加**，例如 `http://127.0.0.1:8000`。
- 朋友用的 Base URL：**要加**，例如 `http://YOUR_SERVER_HOST:8002/v1`。
- `eval/models.json` 的 `base_url`：**要加**，例如 `http://127.0.0.1:8000/v1`。
- `launch_config.json` 的 `served_on`：只填 `host:port`，不要加 `/v1`。

### 後端有 `--api-key`，console 要填哪裡？

看板「設定 → 後端 API Key（全域）」，或「模型後端 → 該模型的後端 API Key」。

- 模型專屬 Key 優先。
- 都沒填 → 不送 `Authorization`。
- 後端有 Key 但 console 沒填 → 上游回 `401`。
- 後端完全沒有 Key 也可以運作，但請用防火牆或 bind `127.0.0.1`，確保只有代理主機連得到後端連接埠；否則任何人可直連並繞過逐朋友配額。

### 留空儲存後，為什麼舊 Key 還在？

這是刻意的「留空保留」設計，避免管理員不小心清空。若從未設定過，留空就是沒有 Key；要真正清除已儲存的值，請勾選「清除已儲存的 Backend Key」再儲存。

### 可以接多個後端嗎？

可以。在「模型後端」新增多筆，每筆有自己的公開 ID、Base URL、Key 與 served model。

注意：同一個後端不建議同時啟用多個登記，避免重複採樣。

### 可以限制某位朋友只能用某個模型嗎？

目前沒有「朋友 × 模型白名單」，只有逐模型配額。若需要嚴格限制，建議分開部署多個 console，或自行加白名單。

---

## 配額

### 配額是每月 1 日重置嗎？

預設是，但每位朋友可以有自己的重置日（1–28）與時間（0–23，HKT）。

### 為什麼 429 的 `reset_ts` 不是 1 日？

因為該朋友有自己的 `reset_day` / `reset_hour`。`reset_ts` 是真正的下期重置時間。

### 為什麼改了重置日，本期用量變成 0？

週期 key 是「本期開始日」。改重置日會即時重新計算本期；新週期可能還沒開始，所以顯示 0。舊紀錄仍在 DB。

### 配額用完會中斷正在跑的回應嗎？

不會。配額在請求開始前檢查；已在跑的長請求會完成，下一個請求才被擋。因此用量可能略超過上限。

### 可以設「每月 31 日」重置嗎？

不行，只支援 1–28，避免 2 月沒有 29–31 日。29–31 日加入的朋友，建議設 28 日或 1 日。

### 可以手動重設本期嗎？

可以。朋友列表 → 管理 → 重設本期用量。這只歸零目前週期，歷史 `usage_log` 仍保留。

---

## 代理與錯誤

### 朋友收到 401？

- Key 錯、被更換、被刪除。
- 沒有用 `Bearer ` 前綴。
- 把後端 Key 當成代理 Key。
- 後端 Key 錯（這時是上游 401，不是代理）。

### 朋友收到 404 `model_not_found`？

朋友填的 `model` 不是 console 的公開 ID，或模型未啟用。用 `GET /v1/models` 確認。

### 朋友收到 429？

本期配額用完，或該模型的配額用完。看 `error.scope`：

- `overall`：朋友總配額。
- `model`：該模型配額。

### 串流有回覆，但用量是 0？

- 後端沒有回 `usage`。
- 後端不支援 `stream_options.include_usage`。
- 朋友直連後端。
- 只呼叫 `/v1/models`，不計費。

### 長題很慢或 502？

- 加大 client timeout。
- 加大 Nginx `proxy_read_timeout`。
- 確認後端沒有被其他 timeout 中斷。
- 長文件可先分段或檢索。

---

## 看板

### 看板全機數字是 0，但代理有流量？

- 後端沒有 `/metrics`。
- `/metrics` 需要 Key，但沒有帶。
- 模型 Base URL 加了 `/v1`。
- 後端重啟，counter 歸零。

先 `curl http://127.0.0.1:8000/metrics` 確認。

### 看板打不開？

```bash
sudo systemctl status everyone-api-token --no-pager
sudo journalctl -u everyone-api-token -n 100 --no-pager
curl -v http://127.0.0.1:8002/healthz
```

### 管理員 Token 在哪？

- systemd + `StateDirectory`：`/var/lib/everyone-api/admin_token.txt`。
- 本機測試：`token-console/admin_token.txt`。
- Docker：volume 內的 `admin_token.txt`。

### 可以更換管理員 Token 嗎？

目前沒有 UI 按鈕。停止服務 → 更新 SQLite `settings.admin_token` → 刪除 `admin_token.txt` → 重啟。詳見 [`token-console.md`](token-console.md)。

---

## Telegram

### 朋友沒有收到通知？

朋友必須先對同一個 Bot 按 Start，Telegram 才允許 Bot 主動發訊息。然後在朋友編輯頁填入 numeric Chat ID。

### 管理員一定要設定 Telegram 嗎？

不用。沒有設定時，警報只出現在看板。代理與配額不受影響。

### 可以每位朋友用不同 Bot 嗎？

目前設計是同一個 Bot、不同 Chat ID。若要不同 Bot，需自行改程式。

---

## 評測

### 為什麼未測要寫 `TBD（未測）`，不能寫 0？

`0` 代表「跑過但全錯」；`TBD` 代表「還沒有數據」。把未測填 0 會讓模型看起來很差，填 100 又會誤導。未測模型也不應參與排名。

### 為什麼 v4 是主要判讀？

v4 的題目更接近真實除錯：12 題 Python 修復、3 題 C sanitizer、1,200+ 行碼定位、Agent 防注入。v3 對某些模型可能飽和，debug-v1 是上一代基準。

### 為什麼模型答案正確，分數卻很低？

可能是 checker 同義詞假陰性。先看 `raw.jsonl`，再用 `audit_v4.py` 重套同一份 raw；不要重跑模型或放寬預算。

### 為什麼 8K 預算下交白卷？

模型把 token 全用在 reasoning。用 16K 重測被截斷的題目；若仍然 0 content，記錄為真實的過度思考。

### 可以只跑幾題嗎？

可以：

```bash
python3 eval_multi.py --models your-model --suite v4 --limit 5
python3 eval_multi.py --models your-model --suite v4 --only v4_dp_01,v4_dp_02
```

`--limit` 只適合熱身，不能當正式分數。

### 報告可以手動改數字嗎？

不建議。報告應由 `fill_report.py` 從 `summary.json` / `raw.jsonl` 產生。手動改數字會失去可審計性。

---

## 部署與資料

### 重啟後 DB 不見？

- Docker 沒有掛 volume。
- `TOKEN_CONSOLE_DATA_DIR` 指向臨時目錄。
- 容器被重建。

### 如何備份？

```bash
sqlite3 token_dash.db ".backup '/backup/token_dash.db'"
```

備份含所有 Key，請加密保存。

### 可以把 DB 或報告推上 GitHub 嗎？

不可以。DB 含朋友 Key、後端 Key、管理員 Token、用量與 IP。報告若含 raw 回答或個人資料，也要先去識別化。

### 可以公開這個 repo 的範例資料嗎？

可以公開程式碼、範本與去識別化的聚合數字；不要公開 `raw.jsonl`、DB、CSV、截圖、真實 IP、朋友資料。

---

## 授權

MIT License。可自由使用、修改、商用，但請保留版權聲明。見 [`../LICENSE`](../LICENSE)。
