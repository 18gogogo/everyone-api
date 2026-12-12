# TOKEN CONSOLE 使用手冊

`TOKEN CONSOLE` 是同一個 Python 服務提供的兩個介面：

- 管理員看板：`http://YOUR_SERVER_HOST:8002/`
- OpenAI 相容代理：`http://YOUR_SERVER_HOST:8002/v1`

朋友只需要第二個；管理員用第一個。

---

## 1. 第一次登入

1. 啟動服務後，讀取管理員 Token：

   ```bash
   cat /var/lib/everyone-api/admin_token.txt
   ```

   若使用本機測試，路徑可能是 `token-console/admin_token.txt`。

2. 打開看板，貼上 Token。
3. Token 會存在瀏覽器 `localStorage`，按「登出」會清除。

管理員 Token 等於最高權限：可以新增／刪除朋友、查看所有人的 Key、改後端 Key、改 Telegram。不要用聊天或截圖傳給別人。

### 1.1 更換管理員 Token

目前版本沒有「變更 Token」按鈕。做法：

```bash
sudo systemctl stop everyone-api-token
sqlite3 /var/lib/everyone-api/token_dash.db \
  "UPDATE settings SET value='NEW_LONG_RANDOM_TOKEN' WHERE key='admin_token';"
sudo rm -f /var/lib/everyone-api/admin_token.txt
sudo systemctl start everyone-api-token
```

重啟後會重新產生 `admin_token.txt`，內容是你設定的新 Token。請先備份 DB。

---

## 2. 新增模型後端

進入「模型後端 → 新增模型」。

| 欄位 | 說明 |
|---|---|
| 公開 ID | 朋友在 client 的 `model` 欄填的值，例如 `your-model` |
| 顯示名稱 | 看板顯示用，例如 `Your Model` |
| 後端 Base URL | 後端根位址，例如 `http://127.0.0.1:8000`；**不要加 `/v1`** |
| 後端 API Key | 選填；留空則用「設定」中的全域 Backend Key |
| 實際模型 ID | 選填；後端 `/v1/models` 回報的 ID。留空則等於公開 ID |
| Context | 選填，例如 `32768` |
| 啟用 | 確定可用後再勾選 |

儲存後：

- 朋友 `GET /v1/models` 會看到已啟用的公開 ID。
- 代理會依朋友請求的 `model` 路由到對應後端。
- 同一個後端不建議同時啟用多個登記，避免重複採樣。

### 2.1 後端 API Key 的 fallback

```text
模型專屬 Key（models.api_key）
  └─ 有值 → 使用
  └─ 空 → 全域 Backend Key（settings.backend_api_key）
          └─ 有值 → 使用
          └─ 空 → 不送 Authorization
```

- 如果後端啟動時有 `--api-key`，console 一定要填同一把，否則上游回 `401`。
- 「留空儲存」＝保留現有值，不會清除。
- 要真正清除，勾選「清除已儲存的 Backend Key」再儲存。
- 朋友永遠看不到這把 Key。

### 2.2 測試後端

```bash
# 後端自己的 /v1/models
curl -s http://127.0.0.1:8000/v1/models \
  -H "Authorization: Bearer $BACKEND_API_KEY" | python3 -m json.tool

# 後端的 metrics（若有）
curl -s http://127.0.0.1:8000/metrics | head
```

若 `/v1/models` 沒有回應，先修後端，不要急著改 console。

---

## 3. 新增朋友與配額

進入「朋友配額 → 新增朋友」。

| 欄位 | 說明 |
|---|---|
| 名稱 | 朋友代號；不可重複 |
| 月配額（tokens） | prompt + completion 合計；`0` = 不限 |
| 每月重置日 | 1–28；建議用加入日 |
| 重置時間 | 0–23（HKT）；建議 00:00 |
| 朋友的 Telegram Chat ID | 選填；朋友要先對 Bot 按 Start |
| 備註 | 選填 |

建立後會顯示一次 `sk-tc-...` Key。之後可在朋友列表按「Key」再次查看。

### 3.1 配額與重置

- 配額是「本期」累計，不是 30 天滾動。
- 每位朋友可以有不同的 `reset_day` / `reset_hour`。
- 到達 80% 發一次預警；到達 100% 再發一次；同一期不會重複轟炸。
- 100% 後，下一個請求回 `429 insufficient_quota`。
- 已在跑的長請求不會被中斷，所以用量可能略超過上限。
- 429 的 `reset_ts` 與回應 header `X-Quota-Reset` 都是真正的下期重置時間（epoch 秒）。

### 3.2 逐模型配額

在朋友列表按「管理 → 各模型配額」，可以對某位朋友、某個模型另設上限。

- `0` = 不另設。
- 總配額與模型配額都會檢查，先到先停。
- 429 的 `scope` 會是 `overall` 或 `model`。

### 3.3 重設、換 Key、刪除

| 操作 | 影響 |
|---|---|
| 重設本期用量 | 把目前週期的 usage 歸零；歷史 `usage_log` 保留 |
| 更換 API Key | 舊 Key 立即失效；朋友需要更新設定 |
| 刪除朋友 | Key 立即失效；歷史用量保留在 DB，但朋友列表不再顯示 |

操作前請確認，尤其是刪除與換 Key。

### 3.4 改重置日的副作用

更改 `reset_day` / `reset_hour` 會即時重新計算本期。若新週期還沒開始，看板上的「本期用量」可能顯示 0；舊週期的紀錄仍在資料庫。這是正常行為，不是資料遺失。

---

## 4. Telegram 通知

### 4.1 建立 Bot

1. 在 Telegram 找 `@BotFather`。
2. 傳 `/newbot`，依指示命名。
3. 記下 Bot Token（格式像 `123456789:AA...`）。
4. 把 Bot 連結（`https://t.me/你的Bot`）給朋友。

### 4.2 管理員 Chat ID

1. 在 Telegram 找 `@userinfobot`，按 Start；它會回覆你的 numeric ID。
2. 或先用 `getUpdates` 讀取。
3. 在看板「設定 → Telegram Chat ID」填入自己的 ID。
4. 勾選「啟用 Telegram 警報」，按「測試 Telegram」。

### 4.3 朋友 Chat ID

1. 朋友先對同一個 Bot 按 **Start**（或發任何一句話）。Telegram 不允許 Bot 主動向未按過 Start 的人發訊息。
2. 朋友取得自己的 numeric Chat ID（`@userinfobot` 可協助）。
3. 管理員在該朋友的「編輯」填入 Chat ID。
4. 之後 80% / 100% 時，管理員一定收到；朋友有填 ID 就收到自己的副本。

朋友的通知只包含自己的用量與下期重置時間，不會看到其他朋友。

### 4.4 沒有 Telegram 怎麼辦

不影響代理與配額；只是警報只出現在看板。你可以定期查看「警報」與朋友表。

---

## 5. 朋友連線教學

這一段可以直接轉給朋友，但請把 `YOUR_SERVER_HOST` 換成實際位址。

### 5.1 連線資訊

| 項目 | 值 |
|---|---|
| Base URL | `http://YOUR_SERVER_HOST:8002/v1` |
| API Key | `sk-tc-...`（管理員發放） |
| Model | 管理員開放的公開 ID，例如 `your-model` |

若使用 Tailscale，Base URL 可能是 `http://YOUR_TAILSCALE_HOST:8002/v1`。不要給朋友後端 `:8000` 的直連位址。

### 5.2 curl

```bash
curl http://YOUR_SERVER_HOST:8002/v1/chat/completions \
  -H "Authorization: Bearer sk-tc-你的KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "your-model",
    "messages": [{"role": "user", "content": "用三句話解釋什麼是 deadlock"}],
    "max_tokens": 512,
    "temperature": 0,
    "stream": false
  }'
```

### 5.3 Python（OpenAI SDK）

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://YOUR_SERVER_HOST:8002/v1",
    api_key="sk-tc-你的KEY",
)

resp = client.chat.completions.create(
    model="your-model",
    messages=[
        {"role": "system", "content": "你是資深 Python 除錯工程師。"},
        {"role": "user", "content": "這段程式為什麼會 double free？"},
    ],
    temperature=0,
    max_tokens=2048,
    timeout=600,
)
print(resp.choices[0].message.content)
```

串流：

```python
stream = client.chat.completions.create(
    model="your-model",
    messages=[{"role": "user", "content": "寫一個執行緒安全的 LRU"}],
    stream=True,
    max_tokens=4096,
    timeout=600,
)
for chunk in stream:
    delta = chunk.choices[0].delta if chunk.choices else None
    if delta and delta.content:
        print(delta.content, end="", flush=True)
```

### 5.4 錯誤處理

| HTTP | code | 意思 | 朋友應該做什麼 |
|---:|---|---|---|
| 401 | `invalid_api_key` | Key 缺少或錯誤 | 檢查 `Bearer sk-...`，不要加引號 |
| 403 | `account_disabled` | Key 被停用 | 問管理員 |
| 404 | `model_not_found` | 模型不存在或未啟用 | 用管理員給的公開 ID |
| 429 | `insufficient_quota` | 本期配額用完 | 看 `reset_ts`，或請管理員加額 |
| 502 / 504 | `upstream_error` | 後端忙碌、重啟或超時 | 幾分鐘後重試；長題要加大 timeout |

### 5.5 朋友常見誤解

- **「為什麼不能直接連後端？」** 直連只計入全機總量，不計入個人配額，等於可以繞過上限；管理員通常會封鎖。
- **「為什麼我的用量是 0？」** 可能只用了 `/v1/models`（不計費），或後端沒有回 `usage`，或你直連了後端。
- **「為什麼回覆很慢？」** 長題與 reasoning 會花很多 token；128K 文件的首字可能超過一分鐘。先用較小 context 或分段。
- **「為什麼只看到 reasoning，沒有 content？」** 這是模型把預算用在思考；把 `max_tokens` 加大，或拆題。若到 16K 仍然只有 reasoning，這是模型本身的過度思考問題。

---

## 6. 管理 API

以下端點需要 `X-Admin-Token`：

| 方法 | 路徑 | 用途 |
|---|---|---|
| GET | `/api/overview?hours=24&model=all` | 看板資料 |
| GET | `/api/models` | 模型清單 |
| POST | `/api/models` | 新增模型 |
| POST | `/api/models/<id>` | 更新模型 |
| GET | `/api/friends/<id>/key` | 查看朋友 Key |
| POST | `/api/friends` | 新增朋友 |
| POST | `/api/friends/<id>/update` | 更新朋友 |
| POST | `/api/friends/<id>/model_quota` | 設逐模型配額 |
| POST | `/api/friends/<id>/reset` | 重設本期 |
| POST | `/api/friends/<id>/rotate` | 更換 Key |
| POST | `/api/friends/<id>/delete` | 刪除朋友 |
| GET | `/api/export.csv` | 匯出 CSV |
| POST | `/api/settings` | 更新設定 |
| POST | `/api/telegram/test` | 測試 Telegram |

朋友用的 OpenAI 端點：

| 方法 | 路徑 | 認證 |
|---|---|---|
| GET | `/v1/models` | 朋友 Key 或管理員 Token |
| POST | `/v1/chat/completions` | 朋友 Key 或管理員 Token |
| GET | `/v1/*` | 轉發到後端 |
| GET | `/healthz` | 公開健康檢查（不含 Key） |

---

## 7. CSV 與資料保留

- 看板「下載本期 CSV」會匯出目前選取範圍的用量。
- CSV 含朋友名稱、模型、配額、用量、prompt / completion、requests。
- `usage_log` 與 `samples` 保留 120 天；`usage_period` 彙總不會因 prune 消失。
- CSV 可能含個人資料；不要公開上傳。

---

## 8. 安全檢查清單

- [ ] 管理員 Token 只放在密碼管理器或受限檔案。
- [ ] `admin_token.txt` 權限 `600`。
- [ ] SQLite 權限 `600`，備份加密。
- [ ] 後端有 `--api-key`，且只允許代理主機連線。
- [ ] 朋友不能直連後端。
- [ ] 看板在 Tailscale / VPN 或 TLS 反向代理後面。
- [ ] 定期更換朋友 Key 與後端 Key。
- [ ] 不在 issue / 截圖 / 聊天貼出 Key。

---

## 9. 常見問題

**Q：朋友 Key 存在哪裡？可以再查看嗎？**

存在 SQLite 的 `friends.api_key`，管理員可在看板按「Key」再次查看。這是明文存儲；資料庫與備份要當成密碼保管。

**Q：可以只給某個朋友用某個模型嗎？**

目前沒有「朋友 × 模型白名單」，只有逐模型配額。若需要嚴格限制，建議分開部署多個 console，或自行加白名單。

**Q：可以多人同時使用嗎？**

可以，但後端與 SQLite 的併發能力有限。vLLM 的 `max_num_seqs`、GPU 記憶體與 SQLite 寫入會是先瓶頸。正式對外前請做壓力測試。

**Q：可以接雲端 API 嗎？**

可以。任何 OpenAI 相容端點都可以；把 `base_url` 與 `api_key` 填好即可。若雲端 API 沒有 `/metrics`，全機圖表會空白，但逐朋友計費仍可用。

**Q：可以備份到 Git 嗎？**

不可以。DB 含所有 Key 與用量，備份應放在加密的私有位置。
