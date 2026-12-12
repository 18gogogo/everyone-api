# 安全與私隱

`everyone-api` 會處理多種憑證與朋友用量資料。這份文件說明哪些資料敏感、如何降低風險，以及外洩時如何處理。

> 本專案不是經過安全審計的多租戶 SaaS。若你要對外收費或公開註冊，請先做完整的威脅模型、壓力測試與法律/私隱評估。

---

## 1. 敏感資料清單

| 資料 | 位置 | 風險 |
|---|---|---|
| 管理員 Token | SQLite `settings.admin_token`、`admin_token.txt` | 可控制所有朋友、模型、後端 Key、Telegram |
| 朋友 API Key | SQLite `friends.api_key` | 可冒用朋友、消耗配額 |
| 後端 API Key | SQLite `models.api_key`、`settings.backend_api_key` | 可直連模型後端、產生費用 |
| Telegram Bot Token | SQLite `settings.telegram_bot_token` | 可冒用 Bot 發訊息 |
| Telegram Chat ID | SQLite `settings.telegram_chat_id`、`friends.tg_chat_id` | 可關聯個人身份 |
| 用量紀錄 | `usage_log`、`usage_period`、CSV | 含朋友名稱、模型、時間、IP |
| metrics 快照 | `samples` | 全機用量與效能 |
| 備份 | `backup_*`、`.db` | 包含以上所有資料 |
| 設定檔 | `.env`、`launch_config.json`、`models.json` | 可能含 Key 與真實位址 |
| 評測 raw | `runs/**/raw.jsonl` | 含完整 prompt / 回答，可能有私人資料 |

### 1.1 明文存儲

朋友 Key 與後端 Key 以明文存在 SQLite，因為管理員需要再次查看與發放。這不是「記住密碼」的密碼管理器；資料庫本身就是密碼。請：

- 資料庫權限 `600`。
- 備份加密。
- 不把 DB 放進 Git、雲端同步資料夾或公開 bucket。
- 更換 Key 時，舊 Key 立即失效。

---

## 2. 威脅模型

### 2.1 朋友之間的隔離

- 朋友只能用自己的 Key 呼叫已啟用模型。
- 朋友看不到其他朋友的 Key、用量、Chat ID。
- 朋友看不到後端 Base URL 與後端 Key。
- 但朋友若知道後端位址，可能直連繞過配額；這必須在網路層封鎖。

### 2.2 管理員帳號

- 管理員 Token 是單一最高權限，沒有角色區分。
- Token 存在瀏覽器 `localStorage`；若看板有 XSS，Token 可能被讀取。
- 沒有內建 2FA、登入速率限制、審計日誌。
- 建議放在 Tailscale / VPN 或受保護的反向代理後面。

### 2.3 代理層

- 代理會轉發朋友送來的 JSON；沒有完整的 schema 驗證。
- 沒有內建速率限制、併發限制、濫用偵測。
- 朋友可以送很大的 body（上限 64 MB）或很長的 prompt；後端會承受成本。
- 若後端支援工具呼叫或圖片，代理會原樣轉發；請確認後端與 client 的行為。

### 2.4 供應鏈

- Python 依賴只有 `requests`（console 與 eval）。
- 建議使用虛擬環境與固定版本，不要用系統 Python 全域安裝。
- 若使用 Docker，請定期重建 image 以取得基礎映像更新。

---

## 3. 部署加固清單

### 3.1 網路

- [ ] 後端只監聽內網或 localhost。
- [ ] 防火牆只允許代理主機連後端。
- [ ] 看板只允許 Tailscale / VPN / 受保護的反向代理。
- [ ] 不把 8002、8000 直接開到公網。
- [ ] 若公開，使用 TLS 1.2+、HSTS、速率限制。
- [ ] 不要把後端位址寫進朋友教學。

### 3.2 主機

- [ ] 用非 root 使用者執行 console。
- [ ] `admin_token.txt` 與 DB 權限 `600`。
- [ ] systemd 使用 `NoNewPrivileges=true`、`PrivateTmp=true`、`ProtectSystem=full`、`ProtectHome=true`。
- [ ] 定期更新 OS 與 Python 依賴。
- [ ] 關閉不需要的 port 與服務。
- [ ] 設定 log 輪替，避免 log 塞滿磁碟。

### 3.3 憑證

- [ ] 管理員 Token 至少 32 bytes 隨機值。
- [ ] 朋友 Key 使用 `sk-tc-` + 隨機值；不要用可預測的名稱。
- [ ] 後端 Key 只給代理；不給朋友。
- [ ] Telegram Bot Token 只放在 DB / 密碼管理器。
- [ ] 定期輪換；朋友離開時立即刪除或更換 Key。
- [ ] 不要把 Key 貼到 issue、截圖、聊天、報告。

### 3.4 資料

- [ ] DB 備份加密，且只放私有位置。
- [ ] CSV 匯出後不要放在公開資料夾。
- [ ] `runs/` 與 `speed_runs/` 不進 Git。
- [ ] 公開報告前，移除 raw prompt / 回答與個人資料。
- [ ] 設定資料保留期限；目前 `usage_log` / `samples` 保留 120 天。

---

## 4. Git 與公開 repo 衛生

### 4.1 `.gitignore` 已涵蓋

```text
.env
admin_token.txt
launch_config.json
models.json
*.db
backup_*/
runs/
speed_runs/
*.jsonl
*.csv
*.log
report/index.html
```

### 4.2 提交前檢查

```bash
git status --short
git diff --cached
```

確認沒有：

- `ghp_`、`github_pat_` 等 GitHub Token。
- `sk-`、`sk-tc-`、`adm_` 等 Key。
- Telegram Bot Token（`123456789:AA...`）。
- 真實 IP、Tailscale IP、SSH 使用者名稱。
- 絕對路徑（`/home/...`、`C:\Users\...`）。
- 朋友名稱、Chat ID、DB、CSV、截圖。

### 4.3 秘密掃描

```bash
# 簡單 grep；不是完整掃描器
git grep -nE 'ghp_|github_pat_|sk-[A-Za-z0-9_-]{16,}|adm_[A-Za-z0-9_-]{16,}|[0-9]{8,}:[A-Za-z0-9_-]{30,}' || true
```

建議另外使用：

- `gitleaks`
- `trufflehog`
- GitHub secret scanning / push protection

### 4.4 如果已經推上公開 repo

1. 立即更換所有可能外洩的 Key：
   - 管理員 Token
   - 朋友 Key
   - 後端 API Key
   - Telegram Bot Token
2. 從 Git 歷史移除檔案（`git filter-repo` 或 BFG）。
3. 強制 push。
4. 通知所有協作者重新 clone。
5. 檢查 GitHub 快取、fork、Actions log。
6. 監控後端與 Telegram 是否有異常使用。

---

## 5. 事故處理

### 5.1 管理員 Token 外洩

```bash
sudo systemctl stop everyone-api-token
sqlite3 /var/lib/everyone-api/token_dash.db \
  "UPDATE settings SET value='NEW_LONG_RANDOM_TOKEN' WHERE key='admin_token';"
sudo rm -f /var/lib/everyone-api/admin_token.txt
sudo systemctl start everyone-api-token
```

重新讀取 `admin_token.txt`，並檢查：

- 是否有新增未知朋友。
- 是否有更換後端 Key。
- 是否有改 Telegram 設定。
- `usage_log` 是否有異常請求。

### 5.2 朋友 Key 外洩

1. 看板 → 該朋友 → 更換 API Key。
2. 舊 Key 立即失效。
3. 檢查該朋友的用量與最近請求。
4. 必要時暫停該朋友。

### 5.3 後端 Key 外洩

1. 在後端更換 `--api-key`。
2. 在 console 更新模型專屬 Key 或全域 Backend Key。
3. 封鎖舊 Key。
4. 檢查後端 log 是否有異常請求。

### 5.4 Telegram Token 外洩

1. 在 BotFather `/revoke` 取得新 Token。
2. 在 console 更新 Bot Token。
3. 重新測試。
4. 檢查 Bot 是否有未知訊息。

---

## 6. 私隱

- 朋友名稱、Chat ID、用量與 IP 屬於個人資料；不要公開。
- 報告與 CSV 公開前，先移除姓名、Chat ID、IP、Key、內部路徑。
- 若你的司法管轄區有個人資料保護法規，請自行確認保留期限、告知義務與刪除權。
- 刪除朋友不會自動刪除歷史 `usage_log`；若需要完全刪除，請另外執行 SQL 或設計資料保留政策。

---

## 7. 不要把這些放進公開 repo

- 原始 `token_dash.db`、`backup_*`。
- `admin_token.txt`。
- 真實 `launch_config.json`、`models.json`（可能含 Key）。
- Telegram Bot Token / Chat ID。
- 朋友 `sk-tc-` Key。
- vLLM `--api-key`。
- 真實內網 IP、Tailscale IP、SSH 使用者名稱。
- 絕對路徑與主機名稱。
- 日誌、截圖、CSV、raw.jsonl。
- 任何含個人資料的報告。

---

## 8. 回報安全問題

請使用 GitHub 的私人安全通報功能，不要在公開 issue 貼出可利用細節或憑證。詳見根目錄 [`SECURITY.md`](../SECURITY.md)。
