# 部署指南

本文以 Linux + systemd 為主，另附 Docker 與 Nginx 範例。所有路徑、使用者、網域都是佔位符，請換成你的環境。

---

## 1. 部署前檢查

- [ ] 已有一個 OpenAI 相容後端，並確認 `GET http://127.0.0.1:8000/v1/models` 有回應。
- [ ] 後端若使用 `--api-key`，已記下該 Key。
- [ ] 已決定 console 要放哪個目錄、用哪個 Linux 使用者執行。
- [ ] 已決定朋友要經 Tailscale / VPN 或公開網域連線。
- [ ] 已確認不會把 `.env`、DB、`admin_token.txt`、Key 提交到 Git。

> 建議拓撲：朋友 → Tailscale / VPN → 代理主機 `:8002` → 內網後端 `:8000`。不要把後端 `:8000` 直接開放給朋友。

---

## 2. systemd 部署

### 2.1 建立使用者與目錄

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin everyoneapi
sudo mkdir -p /opt/everyone-api
sudo chown -R everyoneapi:everyoneapi /opt/everyone-api
```

若你已有一般使用者，也可以直接用該使用者，不一定要新建。

### 2.2 複製程式碼與建立虛擬環境

```bash
sudo -u everyoneapi git clone https://github.com/18gogogo/everyone-api.git /opt/everyone-api
cd /opt/everyone-api

sudo -u everyoneapi python3 -m venv .venv
sudo -u everyoneapi .venv/bin/pip install --upgrade pip
sudo -u everyoneapi .venv/bin/pip install -r requirements.txt
```

### 2.3 建立環境檔

```bash
sudo mkdir -p /etc/everyone-api
sudo tee /etc/everyone-api/token-console.env >/dev/null <<'EOF'
TOKEN_CONSOLE_PORT=8002
TOKEN_CONSOLE_BACKEND=http://127.0.0.1:8000
TOKEN_CONSOLE_DATA_DIR=/var/lib/everyone-api
TOKEN_CONSOLE_DEFAULT_MODEL=your-model
EOF

sudo chown root:everyoneapi /etc/everyone-api/token-console.env
sudo chmod 640 /etc/everyone-api/token-console.env
```

不要把真實後端 Key 寫在這裡；後端 Key 建議在首次登入後於看板設定，會存在 SQLite。

### 2.4 安裝 systemd unit

```bash
sudo cp deploy/everyone-api-token.service /etc/systemd/system/
sudo editor /etc/systemd/system/everyone-api-token.service
```

確認以下欄位：

- `User=` / `Group=`：實際執行使用者。
- `WorkingDirectory=`：`/opt/everyone-api/token-console`。
- `ExecStart=`：`/opt/everyone-api/.venv/bin/python -u /opt/everyone-api/token-console/token_dash.py`。
- `EnvironmentFile=`：`/etc/everyone-api/token-console.env`。
- `StateDirectory=everyone-api`：會建立 `/var/lib/everyone-api` 並設為該使用者所有。

啟動：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now everyone-api-token
sudo systemctl status everyone-api-token --no-pager
sudo journalctl -u everyone-api-token -n 100 --no-pager
```

### 2.5 取得管理員 Token

首次啟動後：

```bash
sudo cat /var/lib/everyone-api/admin_token.txt
```

這是管理員登入看板的 Token。請妥善保存，不要貼到聊天或 Git。檔案的權限應為 `600`。

### 2.6 健康檢查

```bash
curl -s http://127.0.0.1:8002/healthz | python3 -m json.tool
```

正常時會看到：

```json
{
  "ok": true,
  "service": "token-console",
  "models_total": 1,
  "models_enabled": 1,
  "models_up": 1,
  "last_scrape_age_s": 3
}
```

若 `ok` 是 `false`，先看 `models` 陣列內的 `error`，通常是後端未啟動、Base URL 錯誤、或後端 Key 不對。

---

## 3. 後端設定

### 3.1 vLLM 範例

```bash
vllm serve "$YOUR_MODEL_PATH" \
  --served-model-name your-model \
  --host 0.0.0.0 \
  --port 8000 \
  --api-key "$BACKEND_API_KEY" \
  --max-model-len 32768 \
  --gpu-memory-utilization 0.90
```

- `--api-key` 建議設定；沒有設定時，console 的 Backend Key 留空。
- 若後端只給代理主機使用，建議綁定內網 IP 或用防火牆限制來源，不要讓朋友直連。
- vLLM 的 `/metrics` 是 console 全機監控的來源；若使用其他後端，沒有 `/metrics` 也能代理，但全機圖表會空白。

### 3.2 在同一個後端上開放多個模型

在 console 的「模型後端」新增多筆，`base_url` 可以相同，但 `key` 與 `served_model` 要對應後端真正支援的模型。注意 sampler 會對同一個 `/metrics` 重複取樣；若不需要全機數字，可以只啟用一個代表模型。

### 3.3 封鎖直連

若朋友知道後端位址，可能繞過代理與配額。建議：

- 後端只監聽內網或 localhost。
- 防火牆只允許代理主機連 `8000`。
- 後端設定 `--api-key`，Key 只給代理。
- 不要把後端位址寫進朋友教學。

---

## 4. Docker 部署

### 4.1 建置與啟動

```bash
cp .env.example .env
# 編輯 .env；至少確認 TOKEN_CONSOLE_BACKEND

docker compose -f deploy/docker-compose.example.yml up -d --build
docker compose -f deploy/docker-compose.example.yml logs -f
```

資料會存放在名為 `token-console-data` 的 Docker volume。管理員 Token 在：

```bash
docker compose -f deploy/docker-compose.example.yml exec token-console cat /data/admin_token.txt
```

若想直接備份整個 volume，可先查出實際名稱與掛載路徑（Compose 可能會加專案前綴）：

```bash
docker volume ls | grep token-console-data
docker volume inspect <實際名稱>
```

### 4.2 連到主機上的後端

Linux 上 compose 範例使用：

```yaml
extra_hosts:
  - "host.docker.internal:host-gateway"
```

因此 `TOKEN_CONSOLE_BACKEND=http://host.docker.internal:8000` 可以連到主機的 vLLM。若後端在另一台機器，直接填該機器位址。

### 4.3 Docker 注意事項

- `TOKEN_CONSOLE_DATA_DIR=/data`，必須掛載 volume，否則重啟會遺失 DB 與 Token。
- 不要把 Docker socket 掛進容器。
- Dockerfile 已建立非 root 使用者（UID 10001），不需要用 root 長跑。
- 若使用 `network_mode: host`，`ports` 對應會失效，請自行調整。

---

## 5. Nginx + TLS

範例見 [`../deploy/nginx.example.conf`](../deploy/nginx.example.conf)。重點：

```nginx
location / {
    proxy_pass http://127.0.0.1:8002;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;
    proxy_read_timeout 900s;
    proxy_send_timeout 900s;
    client_max_body_size 64m;
}
```

- `proxy_buffering off` 是串流必要條件；否則朋友會覺得回覆一次爆出來。
- `proxy_read_timeout` 要夠長；長題可能跑數分鐘。
- 若公開到網際網路，請加 TLS、速率限制與存取控制。
- 不建議把管理看板與朋友 API 放在完全公開、沒有保護的網域。

---

## 6. 防火牆與網路

```bash
# 只允許 Tailscale / 內網連 8002
sudo ufw allow from 100.64.0.0/10 to any port 8002 proto tcp
sudo ufw allow from 192.168.0.0/16 to any port 8002 proto tcp

# 不開放後端 8000 給朋友
sudo ufw deny 8000/tcp
```

實際網段請依你的環境調整。若使用雲端防火牆，請同步設定安全群組。

---

## 7. 備份與還原

### 7.1 備份

```bash
sudo -u everyoneapi sqlite3 /var/lib/everyone-api/token_dash.db \
  ".backup '/var/backups/everyone-api-$(date +%F-%H%M).db'"
sudo chmod 600 /var/backups/everyone-api-*.db
```

備份包含朋友 Key、後端 Key、管理員 Token，請加密保存，不要上傳到公開位置。

### 7.2 還原

```bash
sudo systemctl stop everyone-api-token
sudo cp /var/backups/everyone-api-YYYY-MM-DD-HHMM.db /var/lib/everyone-api/token_dash.db
sudo chown everyoneapi:everyoneapi /var/lib/everyone-api/token_dash.db
sudo chmod 600 /var/lib/everyone-api/token_dash.db
sudo systemctl start everyone-api-token
```

還原前先備份現有 DB。

---

## 8. 升級

```bash
cd /opt/everyone-api
sudo -u everyoneapi git fetch --all
sudo -u everyoneapi git checkout main
sudo -u everyoneapi git pull

# 備份 DB
sudo -u everyoneapi sqlite3 /var/lib/everyone-api/token_dash.db \
  ".backup '/var/backups/everyone-api-before-upgrade.db'"

sudo -u everyoneapi .venv/bin/pip install -r requirements.txt
sudo systemctl restart everyone-api-token
sudo systemctl status everyone-api-token --no-pager
curl -s http://127.0.0.1:8002/healthz
```

資料庫 schema 會在啟動時自動 `ALTER TABLE` 補欄位；仍建議先備份。

---

## 9. 常見部署錯誤

| 現象 | 可能原因 | 處理 |
|---|---|---|
| `Address already in use` | 8002 被其他服務佔用 | `ss -ltnp | grep 8002`，改 `TOKEN_CONSOLE_PORT` |
| 看板空白 / 401 | Admin Token 錯 | 重新讀 `admin_token.txt` |
| `/healthz` 的 `models_up=0` | 後端未開、Base URL 錯、Key 錯 | 先 `curl` 後端 `/v1/models` 與 `/metrics` |
| 朋友 401 | 朋友 Key 錯或已更換 | 在看板重新查看 / 更換 Key |
| 朋友 404 | 模型未啟用或 ID 錯 | 確認 `/v1/models` 與公開 ID |
| 朋友 429 | 配額用完 | 看 `reset_ts` 或加額 |
| 串流卡住 | Nginx buffering 或 timeout | `proxy_buffering off`、加大 timeout |
| 重啟後資料不見 | Docker 沒掛 volume，或 `DATA_DIR` 指向臨時目錄 | 檢查 volume 與 `TOKEN_CONSOLE_DATA_DIR` |

更多排查見 [`pitfalls.md`](pitfalls.md)。
