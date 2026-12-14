# 部署檢查清單（步驟 4–11）

依序完成，每完成一項就勾選。前置：GitHub repo 程式碼已就緒、
LINE 官方帳號與 Messaging API channel 已建立、GCP 專案已建立並啟用帳單。

## 步驟 4：Cloud Shell 執行 setup_gcp.sh

- [ ] 開啟 [Google Cloud Shell](https://shell.cloud.google.com/)
- [ ] 確認專案：`gcloud config set project <GCP_PROJECT_ID>`
- [ ] clone repo 並進入目錄
- [ ] 執行 `bash setup_gcp.sh`
- [ ] 依畫面指示寫入兩個 LINE 密鑰值到 Secret Manager
      （不要把密鑰貼到聊天或 repo）
- [ ] 抄下最後印出的 5 個變數

## 步驟 5：GitHub Actions Variables

到 GitHub repo → **Settings → Secrets and variables → Actions → Variables**，
逐一新增：

- [ ] `GCP_PROJECT_ID`
- [ ] `GCP_REGION`
- [ ] `GCP_WORKLOAD_IDENTITY_PROVIDER`
- [ ] `GCP_DEPLOY_SERVICE_ACCOUNT`
- [ ] `GCP_RUNTIME_SERVICE_ACCOUNT`

## 步驟 6：條款 PDF

- [ ] 兩份條款 PDF 已放到 `data/pdfs/`（注意：repo 公開，勿放個人資料）
- [ ] 已 commit 並 push 到 `main`

## 步驟 7：觸發部署

- [ ] push 到 `main` 自動觸發，或到 **Actions** 分頁手動執行
      **Deploy to Cloud Run**
- [ ] workflow 成功，摘要顯示 Cloud Run URL
- [ ] 開啟 `<Cloud Run URL>/healthz`，回傳 `{"status":"ok"}`

## 步驟 8：設定 LINE Webhook

- [ ] 在 Cloud Shell 執行 `bash set_line_webhook.sh`
- [ ] 輸出顯示 Webhook endpoint 已設定且測試成功

## 步驟 9：LINE 後台設定

到 LINE Official Account Manager → 設定 → 回應設定：

- [ ] Webhook：開啟
- [ ] 自動回應訊息：關閉
- [ ] Webhook URL 為 `<Cloud Run URL>/webhook`，按「驗證」成功
- [ ] 用手機傳「幫助」給官方帳號，確認 Bot 有回覆選單
- [ ] 傳一個條款關鍵字（例如「住院」），確認有回覆條款段落

## 選用步驟 10：建立試算表

- [ ] 建立 Google 試算表，記下試算表 ID（網址 `/d/` 與 `/edit` 之間）
- [ ] 試算表分享給 runtime service account（編輯者）：
      `line-bot-runtime@<GCP_PROJECT_ID>.iam.gserviceaccount.com`

## 選用步驟 11：啟用試算表紀錄

- [ ] GitHub Actions Variables 新增 `GOOGLE_SHEET_ID=<試算表 ID>`
- [ ] 重新觸發部署（步驟 7）
- [ ] 傳一張照片給 Bot，確認試算表新增一列「照片建檔」
- [ ] 完成一次「保單健診」，確認試算表新增一列「保單健診」
