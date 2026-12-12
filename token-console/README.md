# TOKEN CONSOLE

單一 Python process 的 OpenAI 相容代理與用量看板。完整說明見 [`../docs/token-console.md`](../docs/token-console.md)。

## 檔案

| 檔案 | 用途 |
|---|---|
| `token_dash.py` | 代理、配額、管理 API、Telegram、metrics 取樣 |
| `dashboard.html` | 深色單頁管理介面 |
| `launch_config.example.json` | 預設模型顯示設定範例 |
| `requirements.txt` | Python 依賴 |

## 本機啟動

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

cp launch_config.example.json launch_config.json
export TOKEN_CONSOLE_BACKEND="http://127.0.0.1:8000"
python3 token_dash.py
```

預設監聽 `0.0.0.0:8002`。首次啟動會建立：

- `token_dash.db`（SQLite）
- `admin_token.txt`（管理員 Token）

打開 `http://127.0.0.1:8002/`，輸入 `admin_token.txt`。

## 環境變數

| 變數 | 預設 | 說明 |
|---|---|---|
| `TOKEN_CONSOLE_PORT` | `8002` | 監聽埠 |
| `TOKEN_CONSOLE_BACKEND` | `http://127.0.0.1:8000` | 預設後端，不要加 `/v1` |
| `TOKEN_CONSOLE_DATA_DIR` | 程式目錄 | DB、`launch_config.json`、`admin_token.txt` |
| `TOKEN_CONSOLE_DEFAULT_MODEL` | `your-model` | 預設模型 ID |
| `TOKEN_DASH_ADMIN` | 空 | 只在第一次初始化時使用 |

## 啟動後

1. 「模型後端 → 新增模型」：公開 ID、Base URL（不加 `/v1`）、served model、Key。
2. 「朋友配額 → 新增朋友」：月配額、重置日 1–28、重置時間 0–23（HKT）。
3. 複製 `sk-tc-...` Key 給朋友。
4. 朋友 Base URL：`http://YOUR_SERVER_HOST:8002/v1`。

## 測試

```bash
curl -s http://127.0.0.1:8002/healthz | python3 -m json.tool

curl http://127.0.0.1:8002/v1/chat/completions \
  -H "Authorization: Bearer sk-tc-你的KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"your-model","messages":[{"role":"user","content":"Reply OK"}],"max_tokens":16}'
```

## 安全

- 不要把 `token_dash.db`、`admin_token.txt`、`launch_config.json` 提交到 Git。
- 不要把看板直接開到公網；請用 Tailscale / VPN 或 TLS 反向代理。
- 後端應加 `--api-key` 並封鎖直連，否則朋友可以繞過配額。
- 朋友 Key 以明文存在 SQLite；DB 與備份要當成密碼保管。

部署方式見 [`../docs/deploy.md`](../docs/deploy.md)。
