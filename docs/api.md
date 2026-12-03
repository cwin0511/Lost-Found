# 拾光 Lost&Found — REST 與 WebSocket API 參考手冊

所有端點皆透過 `HTTPS:8443` 提供服務，管理後台 `/admin`、`/pair` 與 `/download` 預設僅允許 `ADMIN_ALLOWED_CIDRS` 內網 IP 存取（外網回傳 `403`）；App API 採 JWT（15 分鐘）＋ Refresh Token 輪換驗證。

## 1. 認證與配對
- `GET /api/health`：健康檢查（公開）。
- `POST /api/auth/login`：`{"username","password"}` → 回傳 `access_token`、`refresh_token`、`role`、`display_name`（同一帳號或 IP 連續錯誤 5 次鎖定 15 分鐘，HTTP `429`）。
- `POST /api/auth/refresh`：以 `refresh_token` 換發新對 Token（舊 Token 即刻撤銷）。
- `POST /api/auth/logout`：撤銷 Refresh Token。
- `GET /api/me`：取得當前使用者資訊。
- `GET /pair`：內網配對頁，產生內嵌 `{"lan","wan","sha256"}` 的 QR Code。

## 2. 掃描歸檔與檔案存取
- `POST /api/items`（管理員）：建立草稿物品，回傳 `{"id"}`。
- `PUT /api/items/{id}/frames/{idx}?session=A|B|R1|R2`（管理員）：Multipart JPEG 上傳（驗證 JPEG 與 `MAX_FRAME_MB` 上限），同 SHA-256 冪等跳過；可選附 `pose` JSON（含 `az`、`el`、`position`）。
- `POST /api/items/{id}/submit`（管理員）：寫入 `found_at`、`location_id`、`storage_slot`、`notes`，狀態轉為 `processing` 並建立照片處理工作。新工作逐張處理多角度照片，不執行 3D 重建；草稿、待補拍與技術失敗的物件可重新送出。
- `GET /api/items/{id}/status`：查詢照片處理步驟、百分比進度、`render_mode` 與錯誤。成功的新物件以 `render_mode=photo` 上架；管理員亦可查看 `metrics_json` 與舊工作之 `preview_ready`。
- `GET /api/items/{id}/preview`（管理員）：舊工作若有 `preview_ready=true`，可下載多角度照片拼圖。
- `POST /api/items/{id}/retake`（管理員）：進入補拍模式（上限 2 次，回傳 `R1`/`R2` 與指引）。
- `GET /api/items/{id}/files/{name}`：支援多角度去背照片 `photo_000.png` 等、主照片 `photo.png`（去背透明 PNG）與靜態 `thumb.jpg`；舊資料仍可讀取 `model.glb`、`spin.webp`、`photo_spin.webp`。

## 3. 混合搜尋與熵減追問
- `POST /api/search`：輸入 `query`、`category`、`color`、`location_id`、`found_from`、`found_to`，以硬篩選＋RRF 融合（`Chinese-CLIP`＋SQLite FTS5＋結構化屬性）建立搜尋階段，並回傳正規化後的 `query_features`、候選清單與 `next_question`。
- `POST /api/search/image`：Multipart 上傳參考圖片去背後，以向量＋主色搜圖；若去背失敗回傳 `503`，不會靜默改用未處理影像。
- `POST /api/search/{session_id}/answer`：提交目前顯示的 `attribute` 與 `answer` 按鈕選項（支援 `"不確定"`），軟性重加權候選集；無效或過期選項回傳 `409`，主要候選 `≤ 5` 件時停止追問。
- `POST /api/search/{session_id}/back`：復原至上一題狀態與候選權重。

## 4. 認領、遺失登記、即時通知與系統更新
- `POST /api/claims` / `GET /api/claims` / `POST /api/claims/{id}/review`（管理員審核核准或退回，並推送 `claim_status` 通知）。
- `POST /api/lost-reports`（支援 JSON 或 Multipart 附圖）/ `GET /api/lost-reports` / `POST /api/lost-reports/{id}/close`（建立時及新物件就緒時雙向比對，達門檻自動推送 `lost_match`）。
- `GET /api/notifications` / `POST /api/notifications/{id}/read`。
- `WSS /ws/notify?token=<access_token>`：免 FCM 即時通知通道（支援 `ping`/`pong` 心跳）。
- `GET /api/locations`（樹狀查詢與管理員 CRUD）、`GET /api/categories`、`GET /api/app/latest`、`GET /download`。
