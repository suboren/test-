# insurance-line-bot

保險 LINE Bot：條款 PDF 關鍵字查詢、保單健診引導、照片建檔，
部署於 Google Cloud Run，透過 GitHub Actions 自動部署。

## 功能

- **條款查詢**：直接輸入關鍵字（或「查詢 住院」），Bot 會搜尋
  `data/pdfs/` 內的條款 PDF，回覆最相關段落並標示來源檔名與頁碼。
- **保單健診**：輸入「保單健診」，依序回答年齡區間、已有保障、
  最擔心風險、每月預算；若已設定 Google 試算表，結果會寫入試算表。
- **照片建檔**：直接傳送保單照片，Bot 回覆確認；若已設定試算表，
  會寫入建檔時間與照片基本資訊。基於隱私，預設**不保存照片本身**。
- **選單**：輸入「幫助」查看功能說明；加入好友時也會自動傳送選單。

## 架構

```
LINE 使用者
   │  Webhook (HTTPS, 簽章驗證)
   ▼
Cloud Run：insurance-line-bot（FastAPI + uvicorn）
   ├─ 條款查詢：pypdf 擷取 data/pdfs/*.pdf，中文 bigram 計分搜尋
   ├─ LINE 回覆：Messaging API reply
   └─ 選用：Google Sheets（照片建檔 / 保單健診紀錄）

GitHub Actions ──Workload Identity Federation──▶ GCP
   build 映像 → Artifact Registry → 部署 Cloud Run
   LINE 密鑰由 Secret Manager 注入，不進 repo
```

## 本機執行與測試

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

# 執行測試（標準函式庫 unittest）
python -m unittest discover -s tests -v

# 本機啟動（需先設定環境變數，見 .env.example）
LINE_CHANNEL_SECRET=... LINE_CHANNEL_ACCESS_TOKEN=... \
  uvicorn app.main:app --host 0.0.0.0 --port 8080
curl http://localhost:8080/healthz
```

## 部署步驟（對應規劃步驟 4–11）

詳細勾選清單見 [docs/DEPLOYMENT_CHECKLIST.md](docs/DEPLOYMENT_CHECKLIST.md)。

### 步驟 4：在 Cloud Shell 執行 setup_gcp.sh

在 Google Cloud Shell clone 本 repo 後執行：

```bash
bash setup_gcp.sh
```

腳本會啟用所需 API、建立 Artifact Registry、部署與 runtime
service account、限定本 repo 的 Workload Identity Federation，
以及兩個 Secret Manager 密鑰容器。執行後依畫面指示寫入 LINE 密鑰值，
並抄下最後印出的 5 個變數。可用環境變數覆寫
`GCP_PROJECT_ID`、`GCP_REGION`（預設 `asia-east1`）、
`GITHUB_REPO`（預設 `suboren/test-`）。

### 步驟 5：GitHub Actions Variables

到 GitHub repo 的 **Settings → Secrets and variables → Actions → Variables**，
逐一新增步驟 4 印出的 5 個變數：

| 變數 | 說明 |
| --- | --- |
| `GCP_PROJECT_ID` | GCP 專案 ID |
| `GCP_REGION` | 部署區域（預設 `asia-east1`） |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | Workload Identity provider 完整資源名稱 |
| `GCP_DEPLOY_SERVICE_ACCOUNT` | GitHub Actions 部署用 service account |
| `GCP_RUNTIME_SERVICE_ACCOUNT` | Cloud Run 執行用 service account |

LINE 的 Channel Secret 與 Access Token **不要**放 GitHub，
它們存放在 GCP Secret Manager（`LINE_CHANNEL_SECRET`、
`LINE_CHANNEL_ACCESS_TOKEN`），部署時自動注入。

### 步驟 6：放入條款 PDF

把兩份條款 PDF 放到 `data/pdfs/` 後 push，見
[data/pdfs/README.md](data/pdfs/README.md)。

> ⚠️ 本 repo 目前是公開的，PDF 任何人都能下載。
> 請只放可公開的條款，不要放含個人資料的文件。

### 步驟 7：觸發部署

push 到 `main` 會自動觸發 `.github/workflows/deploy.yml`，
也可以到 GitHub **Actions** 分頁手動執行 **Deploy to Cloud Run**。
部署完成後，workflow 摘要會顯示 Cloud Run URL 與 Webhook endpoint。

### 步驟 8：設定 LINE Webhook

部署完成後，在 Cloud Shell 執行：

```bash
bash set_line_webhook.sh
```

腳本會查詢 Cloud Run URL、從 Secret Manager 讀取 Access Token
（不會印出），設定 Webhook endpoint 為 `<URL>/webhook` 並測試連通性。

### 步驟 9：LINE 後台設定

到 LINE Official Account Manager（或 LINE Developers Console）：

1. 開啟 **Webhook**（使用 Webhook：開啟）。
2. 關閉**自動回應訊息**，避免與 Bot 回覆重複。
3. 確認 Webhook URL 為 `<Cloud Run URL>/webhook`，並按「驗證」。

### 選用步驟 10–11：Google 試算表

照片建檔與保單健診紀錄才需要：

1. 建立一個 Google 試算表，從網址取得試算表 ID。
2. 把試算表分享給 runtime service account
   （`GCP_RUNTIME_SERVICE_ACCOUNT` 的 email，權限：編輯者）。
3. 在 GitHub Actions Variables 新增 `GOOGLE_SHEET_ID=<試算表 ID>`。
4. 重新觸發部署（步驟 7）讓環境變數生效。

未設定 `GOOGLE_SHEET_ID` 時，Bot 仍可正常運作，
照片與健診只會在對話中確認，不會寫入試算表。

## 隱私與安全

- LINE 密鑰只存放在 Secret Manager，絕不 commit 到 repo 或貼在聊天中。
- Webhook 會驗證 `X-Line-Signature`（HMAC-SHA256）。
- Log 與試算表只記錄遮罩後的 user ID，不記錄完整 ID 或密鑰。
- 照片預設不保存位元組，僅記錄建檔時間與基本資訊。
- 本 repo 公開：`data/pdfs/` 的 PDF 與程式碼皆可被任何人檢視。

## 疑難排解

- **Bot 沒有回應**：確認步驟 9 的 Webhook 已開啟、自動回應已關閉；
  檢查 Cloud Run log 是否有簽章驗證失敗（通常是 Secret 值不正確）。
- **部署失敗：權限不足**：確認步驟 5 的 5 個變數正確，
  且 `setup_gcp.sh` 的 `GITHUB_REPO` 與實際 repo 一致。
- **部署失敗：找不到密鑰版本**：確認已依步驟 4 指示寫入
  `LINE_CHANNEL_SECRET` 與 `LINE_CHANNEL_ACCESS_TOKEN` 的密鑰版本。
- **條款查不到**：確認 PDF 已放到 `data/pdfs/` 並重新部署；
  掃描圖片型 PDF 無法擷取文字，需要先做 OCR。
- **試算表沒寫入**：確認 `GOOGLE_SHEET_ID` 已設定並重新部署，
  且試算表已分享給 runtime service account。
