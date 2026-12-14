#!/usr/bin/env bash
# set_line_webhook.sh — 部署步驟 8：把 LINE Webhook 指向 Cloud Run 服務。
#
# 用法：
#   ./set_line_webhook.sh [CLOUD_RUN_URL]
# 未提供 URL 時，以 gcloud 查詢 Cloud Run 服務 insurance-line-bot 的網址。
#
# LINE Channel Access Token 來源（擇一，絕不印出）：
#   1. 環境變數 LINE_CHANNEL_ACCESS_TOKEN
#   2. Secret Manager 的 LINE_CHANNEL_ACCESS_TOKEN（需 gcloud 已登入）
set -euo pipefail

SERVICE_NAME="insurance-line-bot"
REGION="${GCP_REGION:-asia-east1}"

SERVICE_URL="${1:-}"
if [[ -z "${SERVICE_URL}" ]]; then
  PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
  if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
    echo "錯誤：請提供 Cloud Run URL，或先設定 GCP_PROJECT_ID / gcloud 專案。" >&2
    echo "用法：./set_line_webhook.sh https://insurance-line-bot-xxxx.a.run.app" >&2
    exit 1
  fi
  SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" \
    --region "${REGION}" --project "${PROJECT_ID}" \
    --format='value(status.url)')"
fi
SERVICE_URL="${SERVICE_URL%/}"
ENDPOINT="${SERVICE_URL}/webhook"

TOKEN="${LINE_CHANNEL_ACCESS_TOKEN:-}"
if [[ -z "${TOKEN}" ]]; then
  PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
  if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
    echo "錯誤：找不到 LINE_CHANNEL_ACCESS_TOKEN，且無法判斷 GCP 專案讀取 Secret Manager。" >&2
    exit 1
  fi
  TOKEN="$(gcloud secrets versions access latest \
    --secret LINE_CHANNEL_ACCESS_TOKEN --project "${PROJECT_ID}")"
fi
if [[ -z "${TOKEN}" ]]; then
  echo "錯誤：LINE Channel Access Token 為空，請先完成 setup_gcp.sh 後的密鑰寫入。" >&2
  exit 1
fi

echo "設定 LINE Webhook endpoint：${ENDPOINT}"
http_code="$(curl -sS -o /tmp/line_webhook_response.json -w '%{http_code}' \
  -X PUT "https://api.line.me/v2/bot/channel/webhook/endpoint" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d "{\"endpoint\":\"${ENDPOINT}\"}")"
if [[ "${http_code}" != "200" ]]; then
  echo "錯誤：設定 Webhook 失敗（HTTP ${http_code}），LINE 回應：" >&2
  cat /tmp/line_webhook_response.json >&2 || true
  echo >&2
  exit 1
fi
echo "Webhook endpoint 已設定。"

echo "測試 Webhook 連通性…"
http_code="$(curl -sS -o /tmp/line_webhook_test.json -w '%{http_code}' \
  -X POST "https://api.line.me/v2/bot/channel/webhook/test" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d "{\"endpoint\":\"${ENDPOINT}\"}")"
cat /tmp/line_webhook_test.json
echo
if [[ "${http_code}" != "200" ]]; then
  echo "警告：Webhook 測試回傳 HTTP ${http_code}，請確認 Cloud Run 服務已部署且 /healthz 正常。" >&2
  exit 1
fi
echo "完成。最後請到 LINE 後台（步驟 9）開啟 Webhook 並關閉自動回應訊息。"
