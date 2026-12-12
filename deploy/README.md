# 部署範本

| 檔案 | 用途 |
|---|---|
| `everyone-api-token.service` | systemd unit；含 `StateDirectory` 與基本加固 |
| `Dockerfile` | console 容器映像 |
| `docker-compose.example.yml` | Docker Compose 範例 |
| `nginx.example.conf` | TLS + 串流反向代理範例 |

## systemd

```bash
sudo cp everyone-api-token.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now everyone-api-token
```

先編輯 `User`、`Group`、`WorkingDirectory`、`ExecStart`。完整步驟見 [`../docs/deploy.md`](../docs/deploy.md)。

## Docker

從 repo 根目錄：

```bash
docker compose -f deploy/docker-compose.example.yml up -d --build
```

## Nginx

把 `nginx.example.conf` 的 `YOUR_DOMAIN`、憑證路徑改成實際值。重點是 `proxy_buffering off` 與足夠的 `proxy_read_timeout`。

## 安全

- 不要把 `.env`、DB、`admin_token.txt` 放進 image。
- 不要把 Docker socket 掛進容器。
- 不要直接把 8002 開到公網。
- 後端應加 `--api-key` 並封鎖直連。
