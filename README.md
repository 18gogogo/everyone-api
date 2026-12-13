<p align="center">
  <a href="https://buymeacoffee.com/tenantreview">
    <img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" height="60">
  </a>
</p>

# everyone-api（人人都是api商）

把一台本機 GPU 上的 OpenAI 相容模型，變成朋友可以使用的 API 服務：逐朋友 Key、逐朋友月配額、逐朋友重置日、用量看板、Telegram 警報，以及一套可重複的模型速度與智力評測工具。

> 展示頁：<https://18gogogo.github.io/everyone-api/>
>
> 本專案只提供程式碼、範本與去識別化文件。請勿把 `.env`、SQLite 資料庫、`admin_token.txt`、Telegram Token、朋友 Key、後端 API Key 或真實 IP 提交到 Git。

---

## 這個專案解決什麼問題

多數本機模型服務只有一組共用 API Key，沒有「哪位朋友用了多少 token」的概念。`everyone-api` 在模型前面加一層輕量代理：

- 朋友拿到自己的 `sk-tc-...` Key，只能經代理使用已開放的模型。
- 代理按朋友、按模型記錄 prompt / completion token。
- 月配額用完回 `429 insufficient_quota`，並告訴朋友下一次重置時間。
- 管理員用深色看板查看全機與逐朋友用量，必要時用 Telegram 收到 80% / 100% 警報。
- 同一套代理可以接多個 OpenAI 相容後端，不限於 vLLM。
- 附帶 `debug-v1`、`v3`、`v4` 題庫與深色報告模板，讓「換模型」有可比較的本地數據，而不是只看網上分數。

本專案由一次真實的本地 vLLM 部署整理而成。範例數據來自 **Qwen3.8-27B**，但程式不綁定特定模型。

---

## 功能一覽

| 功能 | 說明 |
|---|---|
| OpenAI 相容代理 | `/v1/models`、`/v1/chat/completions`；支援串流、工具呼叫與一般 OpenAI 參數 |
| 逐朋友 Key | 新 Key 格式 `sk-tc-...`；可停用、更換、刪除 |
| 月配額 | 以 prompt + completion tokens 計；`0` 代表不限 |
| 逐模型配額 | 可對某位朋友、某個模型另設上限，先到先停 |
| 逐朋友重置 | 每月 1–28 日、0–23 時（HKT）；預設 1 日 00:00 |
| 超額回應 | `429 insufficient_quota`，附 `scope`、`reset_ts`、`period` |
| 多模型後端 | 公開 ID、顯示名稱、Base URL、served model、context、後端 Key |
| 後端 Key fallback | 模型專屬 Key 優先，否則用全域 `backend_api_key` |
| 用量看板 | 全機 metrics、逐朋友配額、最近請求、CSV 匯出；保留 120 天 |
| Telegram | 管理員一定收到；朋友可填自己的 Chat ID 收到自己的副本 |
| 評測工具 | `debug-v1` 40 題、`v3` 53 題、`v4` 40 題；未測寫 `TBD（未測）` |
| 報告 | 深色 HTML 模板；數字由 `summary.json` / `raw.jsonl` 填入 |

---

## 架構

```mermaid
flowchart LR
  F["朋友 Client<br/>Bearer sk-tc-..."] --> P["TOKEN CONSOLE<br/>:8002"]
  A["管理員瀏覽器<br/>X-Admin-Token"] --> P
  P -->|"轉發 /v1/*"| B["OpenAI 相容後端<br/>vLLM / Ollama / 雲端 API"]
  P -->|"每 10 秒 GET /metrics"| B
  P --- D[("SQLite<br/>配額、用量、設定")]
  P -.->|"80% / 100%"| T["Telegram Bot"]
  E["eval_multi.py"] -->|"/v1/chat/completions"| B
  E --> R["raw.jsonl / summary.json"]
  R --> H["report/index.template.html"]
```

重點：

1. **朋友只連代理**，不直接連 GPU 後端。直連後端會繞過個人配額。
2. **代理與看板是同一個 Python 服務**，不需要 Flask / FastAPI；只用標準庫加 `requests`。
3. **全機數字**來自後端 `/metrics`；**朋友數字**只計經代理、帶朋友 Key 的請求。
4. 後端若沒有 Prometheus `/metrics`，代理與配額仍可用，但看板的全機曲線會是空的。

更完整的資料流、資料表與配額週期算法，見 [`docs/architecture.md`](docs/architecture.md)。

---

## 快速開始

### 0. 前置需求

- Linux 伺服器（建議 Ubuntu 22.04 / 24.04）或 Windows 本機測試。
- Python 3.10+。
- 一個 OpenAI 相容後端，例如 vLLM、Ollama、LM Studio 或雲端 API。
- 若要給朋友從外網使用：Tailscale、WireGuard 或帶 TLS 的反向代理，**不要直接把看板暴露到公網**。

### 1. 取得程式碼

```bash
git clone https://github.com/18gogogo/everyone-api.git
cd everyone-api

python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell：

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. 啟動模型後端

以下只是 vLLM 範例，請換成你的模型路徑與參數：

```bash
vllm serve "$YOUR_MODEL_PATH" \
  --served-model-name your-model \
  --host 0.0.0.0 \
  --port 8000 \
  --api-key "$BACKEND_API_KEY" \
  --max-model-len 32768
```

- 如果沒有設定 `--api-key`，代理的「後端 API Key」可以留空。
- 如果有設定 `--api-key`，必須在 console 的「設定 → 後端 API Key」填入同一把，否則上游會回 `401`。
- 建議只讓代理主機連得到後端連接埠，不要讓朋友直連。

### 3. 啟動 TOKEN CONSOLE

```bash
cp token-console/launch_config.example.json token-console/launch_config.json

export TOKEN_CONSOLE_BACKEND="http://127.0.0.1:8000"
export TOKEN_CONSOLE_DATA_DIR="$PWD/token-console"
python3 token-console/token_dash.py
```

首次啟動會：

- 建立 `token-console/token_dash.db`（SQLite）。
- 建立 `token-console/admin_token.txt`，內容是管理員 Token。
- 在 `8002` 埠提供看板與代理。

打開 `http://YOUR_SERVER_HOST:8002/`，輸入 `admin_token.txt` 內的 Token。

> `TOKEN_CONSOLE_DATA_DIR` 可以指向任何可寫目錄。生產環境建議放在 `/var/lib/everyone-api`，由 systemd 的 `StateDirectory` 管理權限。

### 4. 新增後端與朋友

1. 登入看板，進入「模型後端 → 新增模型」。
2. 填寫：
   - 公開 ID：朋友在 client 填的 `model`，例如 `your-model`。
   - 顯示名稱：例如 `Your Model`。
   - 後端 Base URL：例如 `http://127.0.0.1:8000`，**不要加 `/v1`**。
   - 後端 API Key：選填；留空則用全域 Backend Key。
   - 實際模型 ID：選填；留空則等於公開 ID。
   - Context：選填，例如 `32768`。
3. 儲存並啟用。
4. 進入「朋友配額 → 新增朋友」，設定名稱、月配額、每月重置日與時間。
5. 複製產生的 `sk-tc-...` Key 給朋友。

### 5. 測試代理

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

成功會回傳 OpenAI 格式 JSON。常用錯誤：

| HTTP | code | 意思 |
|---:|---|---|
| 401 | `invalid_api_key` | Key 缺少或錯誤 |
| 403 | `account_disabled` | Key 已停用 |
| 404 | `model_not_found` | 模型不存在或未啟用 |
| 429 | `insufficient_quota` | 本期配額用完；看 `reset_ts` |
| 502 / 504 | `upstream_error` | 後端忙碌、重啟或超時 |

朋友端的完整教學見 [`docs/token-console.md`](docs/token-console.md)。

---

## 目錄結構

```text
everyone-api/
├── README.md
├── index.html
├── LICENSE
├── .env.example
├── .gitignore
├── .nojekyll
├── requirements.txt
├── deploy/
│   ├── Dockerfile
│   ├── docker-compose.example.yml
│   ├── everyone-api-token.service
│   └── nginx.example.conf
├── docs/
│   ├── architecture.md
│   ├── case-study-qwen38.md
│   ├── deploy.md
│   ├── evaluation.md
│   ├── faq.md
│   ├── pitfalls.md
│   ├── security.md
│   └── token-console.md
├── eval/
│   ├── eval_core.py
│   ├── eval_multi.py
│   ├── debug_suite.py
│   ├── debug_suite_v4.py
│   ├── intelligence_eval_v3.py
│   ├── v3_adapter.py
│   ├── metrics.py
│   ├── speed_bench_v2.py
│   ├── audit_v4.py
│   ├── retest_v4.py
│   └── models.example.json
├── report/
│   ├── fill_report.py
│   ├── index.template.html
│   └── example-qwen38.html
└── token-console/
    ├── token_dash.py
    ├── dashboard.html
    ├── launch_config.example.json
    └── requirements.txt
```

---

## 設定說明

### 環境變數

| 變數 | 預設 | 說明 |
|---|---|---|
| `TOKEN_CONSOLE_PORT` | `8002` | 看板與代理連接埠 |
| `TOKEN_CONSOLE_BACKEND` | `http://127.0.0.1:8000` | 沒有模型登記時使用的預設後端；只填 host:port，不要加 `/v1` |
| `TOKEN_CONSOLE_DATA_DIR` | 程式所在目錄 | SQLite、`launch_config.json`、`admin_token.txt` 的位置 |
| `TOKEN_CONSOLE_DEFAULT_MODEL` | `your-model` | 朋友沒有指定 `model` 時使用的預設模型 |
| `TOKEN_DASH_ADMIN` | 空 | 只在資料庫第一次初始化時使用；之後請在資料庫或設定中管理 |

`launch_config.json` 只用來顯示預設模型資訊：

```json
{
  "model": "your-model",
  "label": "Your Model",
  "served_on": "127.0.0.1:8000",
  "max_model_len": 32768
}
```

### 兩種 Base URL 不要混淆

| 用途 | 是否加 `/v1` | 範例 |
|---|---|---|
| console 的「後端 Base URL」 | 不加 | `http://127.0.0.1:8000` |
| console 給朋友的 Base URL | 要加 | `http://YOUR_SERVER_HOST:8002/v1` |
| `eval/models.json` 的 `base_url` | 要加 | `http://127.0.0.1:8000/v1` |
| `launch_config.json` 的 `served_on` | 只填 host:port | `127.0.0.1:8000` |

---

## 評測工具

`eval/` 是一套可比較任何 OpenAI 相容端點的本地題庫：

- `debug-v1`：40 題除錯／逆向／系統專項。
- `v3`：53 題通用能力，適合廣度對照。
- `v4`：40 題進階除錯，**主要判讀依據**；包含真實單元測試與 C sanitizer。
- 未測的模型寫 `TBD（未測）`，不以 `0` 分代替，也不參與排名。
- 程式題會真正執行測試，不是人眼評分。
- `finish_reason=length` 會如實記錄；必要時用 16K 重測，並區分「預算不足」與「模型過度思考」。

快速開始：

```bash
cd eval
cp models.example.json models.json
# 編輯 models.json，填入 base_url（含 /v1）、model、api_key

python3 eval_multi.py --list
python3 eval_multi.py --models your-model --suite v4 --limit 5
python3 eval_multi.py --models your-model --suite v4
python3 metrics.py runs/<run>/v4/your-model
```

完整流程、評分規則與報告產生方式見 [`docs/evaluation.md`](docs/evaluation.md)。

---

## 範例結果：Qwen3.8-27B

以下數據來自本專案整理前的真實本地 run；不是網上抄錄的分數，也不是通用排行榜。

| 項目 | 結果 |
|---|---:|
| v4 標準（原始 `summary.json`） | 32/40（80.0%） |
| v4 標準（checker 人工複核後，同一份 raw） | **34/40（85.0%）** |
| v4 16K 能力（6 題截斷重測） | **37/40（92.5%）** |
| 速度：TTFT 平均 | **181.93 ms** |
| 速度：輸出平均 | **46.34 tok/s** |
| 長文件：8K / 32K / 128K | 5/5 找到答案 |
| 最弱項 | 深度除錯 7/12；6 題在 8K 預算下只思考、沒有交答案 |

判讀：

- 短題反應快，但難題的 reasoning token 佔比很高；v4 的 completion token 有 94.6% 是看不到的 reasoning。
- 8K 標準預算下有 6 題 `finish_reason=length`；放寬到 16K 只救回 3 題，另外 3 題連 16K 都思考用盡。這是真實的過度思考成本，不只是預算不足。
- 34/40 與 32/40 的差異來自 checker 同義詞假陰性；只重套同一份 `raw.jsonl`，沒有重跑模型、沒有放寬預算。原始分數與複核後分數都應保留。

完整表格、分項與限制見 [`docs/case-study-qwen38.md`](docs/case-study-qwen38.md)。可直接用瀏覽器打開 [`report/example-qwen38.html`](report/example-qwen38.html)。

---

## 部署

### systemd（建議）

```bash
sudo mkdir -p /opt/everyone-api
sudo cp -r token-console /opt/everyone-api/
sudo cp deploy/everyone-api-token.service /etc/systemd/system/
# 編輯 service：User、Group、WorkingDirectory、ExecStart
sudo systemctl daemon-reload
sudo systemctl enable --now everyone-api-token
sudo systemctl status everyone-api-token
```

### Docker

```bash
docker compose -f deploy/docker-compose.example.yml up -d --build
```

### 反向代理與 TLS

請參考 [`deploy/nginx.example.conf`](deploy/nginx.example.conf)。若只在朋友之間使用，Tailscale 或 WireGuard 通常比公開網域更簡單、更安全。

完整步驟、權限、備份與升級方式見 [`docs/deploy.md`](docs/deploy.md)。

---

## 安全須知

- **不要提交**：`.env`、`token_dash.db`、`admin_token.txt`、`launch_config.json`、`models.json`、`backup_*`、`*.log`、`runs/`、`speed_runs/`、截圖。
- **管理員 Token 等於最高權限**：不要貼到聊天、報告或 issue；懷疑洩漏就立即更換。
- **朋友 Key 存在 SQLite**：資料庫與備份要當成密碼保管；備份要加密。
- **後端要加 Key 並封鎖直連**：否則朋友可以繞過代理與個人配額。
- **看板不要直接暴露公網**：至少放在 Tailscale / VPN 後面；若要公開，必須加 TLS、存取控制與速率限制。
- 本專案是小型團隊工具，不是經過安全審計的多租戶 SaaS。正式對外收費前，請自行做威脅模型與壓力測試。

更多檢查清單見 [`docs/security.md`](docs/security.md)。

---

## 常見問題

- 為什麼朋友收到 `401`？→ Key 錯誤，或後端 `--api-key` 與 console 的全域 Backend Key 不一致。
- 為什麼 `429` 的 `reset_ts` 不是每月 1 日？→ 每位朋友可以有自己的重置日與時間。
- 為什麼改了重置日，本期用量變成 0？→ 新的週期可能還沒開始；舊紀錄仍在資料庫。
- 為什麼串流有回覆但沒有計費？→ 後端沒有回 `usage`；代理會強制 `stream_options.include_usage=true`，但後端必須支援。
- 為什麼朋友看不到模型？→ 模型未啟用，或朋友填錯公開 ID。

其餘問題見 [`docs/faq.md`](docs/faq.md)，實際踩坑與排查順序見 [`docs/pitfalls.md`](docs/pitfalls.md)。

---

## 授權

MIT License。見 [`LICENSE`](LICENSE)。

專案名稱：`everyone-api`（人人都是api商）。
