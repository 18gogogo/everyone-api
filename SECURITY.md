# 安全政策

## 請勿公開的資料

以下資料不應出現在 issue、pull request、截圖或 commit：

- `admin_token.txt`、任何管理員 Token。
- Telegram Bot Token、Chat ID。
- 朋友的 `sk-tc-...` Key。
- 後端 API Key（vLLM `--api-key`、雲端 API Key）。
- `token_dash.db`、`backup_*`、`*.log`、`runs/`、`speed_runs/`。
- 真實內網 IP、Tailscale IP、SSH 使用者名稱、絕對路徑。
- 含個人資料的用量 CSV 或報告。

## 回報漏洞

請不要在公開 issue 張貼可利用細節或憑證。請使用 GitHub 的私人安全通報功能（Security → Advisories），或直接聯絡維護者。請提供：

- 受影響的版本或 commit。
- 重現步驟。
- 影響範圍（例如能否繞過配額、讀取他人 Key、取得管理員權限）。
- 建議修法（如果已知）。

## 支援範圍

本專案是小型團隊工具，不保證經過完整安全審計。正式對外提供服務前，請自行完成：

- TLS 與反向代理設定。
- 防火牆與網路分段。
- 備份加密與還原演練。
- 密鑰輪換與最小權限。
- 壓力測試與濫用防護。

更多檢查清單見 [`docs/security.md`](docs/security.md)。
