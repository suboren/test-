#!/usr/bin/env bash
# setup_gcp.sh — 部署步驟 4：在 Google Cloud Shell 執行。
#
# 建立 GCP 部署所需資源（可重複執行，idempotent），最後印出
# 5 個要填入 GitHub Actions Variables 的變數（步驟 5）。
# 本腳本不會印出任何密鑰值。
#
# 可用環境變數覆寫：
#   GCP_PROJECT_ID  GCP 專案 ID（未設定時讀取 gcloud 目前專案）
#   GCP_REGION      部署區域（預設 asia-east1，台灣）
#   GITHUB_REPO     GitHub repo（預設 suboren/test-）
set -euo pipefail

REGION="${GCP_REGION:-asia-east1}"
GITHUB_REPO="${GITHUB_REPO:-suboren/test-}"
SERVICE_NAME="insurance-line-bot"
AR_REPO="insurance-line-bot"
DEPLOY_SA_NAME="github-deployer"
RUNTIME_SA_NAME="line-bot-runtime"
WIF_POOL="github-pool"
WIF_PROVIDER="github-provider"

PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "錯誤：找不到 GCP 專案。請先執行 gcloud config set project <PROJECT_ID>，" >&2
  echo "或以 GCP_PROJECT_ID=<PROJECT_ID> ./setup_gcp.sh 執行。" >&2
  exit 1
fi

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
DEPLOY_SA="${DEPLOY_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
RUNTIME_SA="${RUNTIME_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
PROVIDER_RESOURCE="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/providers/${WIF_PROVIDER}"

echo "專案：${PROJECT_ID}（${PROJECT_NUMBER}）  區域：${REGION}  GitHub repo：${GITHUB_REPO}"

echo "==> 啟用 API"
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  iamcredentials.googleapis.com \
  sts.googleapis.com \
  secretmanager.googleapis.com \
  sheets.googleapis.com \
  drive.googleapis.com \
  generativelanguage.googleapis.com \
  --project "${PROJECT_ID}"

echo "==> Artifact Registry repo：${AR_REPO}"
if ! gcloud artifacts repositories describe "${AR_REPO}" \
    --location "${REGION}" --project "${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format docker \
    --location "${REGION}" \
    --description "insurance-line-bot images" \
    --project "${PROJECT_ID}"
fi

echo "==> Service accounts"
for sa_name in "${DEPLOY_SA_NAME}" "${RUNTIME_SA_NAME}"; do
  if ! gcloud iam service-accounts describe \
      "${sa_name}@${PROJECT_ID}.iam.gserviceaccount.com" \
      --project "${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud iam service-accounts create "${sa_name}" \
      --display-name "${sa_name}" \
      --project "${PROJECT_ID}"
  fi
done

echo "==> Workload Identity pool / provider（限定 GitHub repo：${GITHUB_REPO}）"
if ! gcloud iam workload-identity-pools describe "${WIF_POOL}" \
    --location global --project "${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "${WIF_POOL}" \
    --location global \
    --display-name "GitHub Actions" \
    --project "${PROJECT_ID}"
fi
if ! gcloud iam workload-identity-pools providers describe "${WIF_PROVIDER}" \
    --location global --workload-identity-pool "${WIF_POOL}" \
    --project "${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "${WIF_PROVIDER}" \
    --location global \
    --workload-identity-pool "${WIF_POOL}" \
    --display-name "GitHub" \
    --issuer-uri "https://token.actions.githubusercontent.com" \
    --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository" \
    --attribute-condition "assertion.repository=='${GITHUB_REPO}'" \
    --project "${PROJECT_ID}"
fi

echo "==> IAM 權限"
# 部署帳戶：推映像、部署 Cloud Run（run.admin 含設定 --allow-unauthenticated 所需的 IAM 權限）
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member "serviceAccount:${DEPLOY_SA}" \
  --role "roles/artifactregistry.writer" --quiet >/dev/null
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member "serviceAccount:${DEPLOY_SA}" \
  --role "roles/run.admin" --quiet >/dev/null
# 部署帳戶可以指定 runtime 帳戶執行服務
gcloud iam service-accounts add-iam-policy-binding "${RUNTIME_SA}" \
  --member "serviceAccount:${DEPLOY_SA}" \
  --role "roles/iam.serviceAccountUser" \
  --project "${PROJECT_ID}" --quiet >/dev/null
# GitHub Actions（限定 repo）可以冒用部署帳戶
gcloud iam service-accounts add-iam-policy-binding "${DEPLOY_SA}" \
  --member "principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/attribute.repository/${GITHUB_REPO}" \
  --role "roles/iam.workloadIdentityUser" \
  --project "${PROJECT_ID}" --quiet >/dev/null

echo "==> Secret Manager 密鑰（只建容器，不寫入值）"
for secret in LINE_CHANNEL_SECRET LINE_CHANNEL_ACCESS_TOKEN GEMINI_API_KEY; do
  if ! gcloud secrets describe "${secret}" \
      --project "${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud secrets create "${secret}" \
      --replication-policy automatic \
      --project "${PROJECT_ID}"
  fi
  gcloud secrets add-iam-policy-binding "${secret}" \
    --member "serviceAccount:${RUNTIME_SA}" \
    --role "roles/secretmanager.secretAccessor" \
    --project "${PROJECT_ID}" --quiet >/dev/null
done
# 部署帳戶只需能查看 GEMINI_API_KEY 是否已有啟用版本（決定是否掛載），
# viewer 不含讀取值權限。
gcloud secrets add-iam-policy-binding GEMINI_API_KEY \
  --member "serviceAccount:${DEPLOY_SA}" \
  --role "roles/secretmanager.viewer" \
  --project "${PROJECT_ID}" --quiet >/dev/null

cat <<EOF

================================================================
GCP 基礎設定完成。接下來請依序完成：

1) 寫入 LINE 密鑰值（在 Cloud Shell 執行，不要把值貼到聊天或 repo）：
   printf %s '你的 Channel Secret' | gcloud secrets versions add LINE_CHANNEL_SECRET --data-file=- --project ${PROJECT_ID}
   printf %s '你的 Channel Access Token' | gcloud secrets versions add LINE_CHANNEL_ACCESS_TOKEN --data-file=- --project ${PROJECT_ID}
   選用 AI 功能再寫入 Gemini 金鑰（未寫入時條款問答用關鍵字搜尋 fallback）：
   printf %s '你的 Gemini API Key' | gcloud secrets versions add GEMINI_API_KEY --data-file=- --project ${PROJECT_ID}

2) 部署步驟 5：把下面 5 個變數逐一加進 GitHub repo
   ${GITHUB_REPO} 的 Settings > Secrets and variables > Actions > Variables：

GCP_PROJECT_ID=${PROJECT_ID}
GCP_REGION=${REGION}
GCP_WORKLOAD_IDENTITY_PROVIDER=${PROVIDER_RESOURCE}
GCP_DEPLOY_SERVICE_ACCOUNT=${DEPLOY_SA}
GCP_RUNTIME_SERVICE_ACCOUNT=${RUNTIME_SA}

3) 選用（步驟 10-11）：若要用 Google 試算表，另外新增 Variable
   GOOGLE_SHEET_ID=<試算表 ID>，並把試算表分享給 runtime 帳戶：
   ${RUNTIME_SA}
================================================================
EOF
