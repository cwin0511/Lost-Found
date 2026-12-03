# 拾光 Lost&Found — Windows 部署與對外連線維運指南

## 一、本機目錄與硬體配置
- **專案程式碼**：`C:\lostfound\`（`server\`、`android\`、`docs\`、`tools\`）
- **資料與產物目錄**：`C:\lostfound-data\`（`db\`、`items\`、`models\`、`logs\`、`apk\`、`certs\`、`bench\`）
- **測試主機規格**：AMD Ryzen 5 5600 / 16 GB RAM / RX 6800 XT（DirectML 加速去背；無 CUDA 環境採 COLMAP + OpenMVS CPU 重建）。

## 二、初次初始化設定
```powershell
cd C:\lostfound\server
.\scripts\setup_windows.ps1
```
此腳本會自動產生隨機 16 碼強密碼之 DEMO 帳號（`admin`、`owner`，寫入 `C:\lostfound\server\DEMO_ACCOUNTS.txt`，不納入 Git）、安全 `.env` 密鑰與預設 SAN 自簽 EC P-256 憑證。

### 選填：設定 Gemini API 與外網 No-IP 主機
編輯 `C:\lostfound\server\.env`：
```env
GEMINI_API_KEY=你的金鑰
GEMINI_MODEL=gemini-2.5-flash
WAN_HOST=你的主機.ddns.net
PUBLIC_IP=你的固定公網IP
LAN_URL=https://<本機固定內網IP>:8443
```
設定完成後重新簽發憑證讓 SAN 包含 No-IP 網域與公網 IP：
```powershell
uv run python scripts/gen_cert.py --force
```

## 三、路由器 Port Forwarding 與 CGNAT 檢測
1. **路由器設定**：於家用路由器設定 DHCP 靜態保留給本機內網 IP，僅轉發 **TCP `8443` → 本機 `:8443`**（外網絕不暴露 HTTP 80 或其他管理埠）。
2. **Windows 防火牆**：以系統管理員身分執行 `C:\lostfound\server\scripts\configure_firewall.ps1` 開啟 `TCP 8443` 入站規則。
3. **CGNAT 確認**：比較路由器 WAN 介面顯示的 IP 與本機查詢 `https://ifconfig.me` 是否一致：
   - **一致**：Port Forwarding 與 No-IP 固定 IP 即刻生效。
   - **不一致（電信商位於 CGNAT 雙層 NAT 後方）**：Port Forwarding 無法從外網直達，請改用 `cloudflared tunnel --url https://localhost:8443 --no-tls-verify` 作為外網通道備案，並將產生的 `https://...trycloudflare.com` 填入 `WAN_HOST` 供 App 切換。
4. **進階網域憑證**：若後續持有自訂網域且已開通 80/443 驗證，可使用 `win-acme (wacs.exe)` 申請 Let's Encrypt 憑證並替換 `C:\lostfound-data\certs\server.crt` 與 `server.key`；DEMO 預設自簽憑證已由 App 端進行 SHA-256 指紋釘選保護。

## 四、啟動服務與註冊開機常駐（Windows 排程 / WinSW）
- 手動啟動（開兩個終端機）：
  1. API＋管理後台：`C:\lostfound\server\scripts\run_server.ps1`
  2. 3D 重建與 AI 工作器：`cd C:\lostfound\server; uv run python -m app.worker.runner`
- 一鍵註冊背景常駐服務／工作排程：
  ```powershell
  powershell -ExecutionPolicy Bypass -File C:\lostfound\server\scripts\install_services.ps1
  ```

## 五、備份與 6 個月保管期限機制
- **每日線上備份**：執行 `C:\lostfound\server\scripts\backup.ps1` 會使用 SQLite Online Backup API 安全備份資料庫並打包 `items/` 與 `certs/` 至 `C:\lostfound-data\backups\`。
- **6 個月逾期排程**：FastAPI 啟動時與每 24 小時自動執行一次保管掃描：
  - `found_at` 滿 173–180 天：推送到期前 7 天提醒通知給所有管理員。
  - `found_at` 超過 180 天且仍為 `available`：自動轉為 `expired` 並記錄審計日誌。
