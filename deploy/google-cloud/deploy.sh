#!/usr/bin/env bash
# Run in Google Cloud Shell from the extracted package.
set -euo pipefail
cd "$(dirname "$0")"
trap 'echo "Lỗi ở dòng $LINENO. Xem thông báo phía trên." >&2' ERR

project=$(gcloud config get-value project)
if [[ -z "$project" || "$project" == "(unset)" || ! -f app/Dockerfile ]]; then
    echo "Chọn dự án trên Cloud Shell và giải nén gói trước khi chạy." >&2
    exit 1
fi
region=asia-southeast1
instance=attendance-db
secret=attendance-database-url
runtime="attendance-app@$project.iam.gserviceaccount.com"
builder="attendance-build@$project.iam.gserviceaccount.com"
export CLOUDSDK_CORE_PROJECT="$project"

# Check the existing instance before modifying IAM or provisioning anything.
# A failed lookup can mean missing permissions or a pending operation.
echo "Kiểm tra Cloud SQL $instance trong dự án $project..."
if ! info=$(gcloud sql instances describe "$instance" --project="$project" --quiet \
    --format='value(connectionName,databaseVersion,state,settings.activationPolicy,settings.ipConfiguration.ipv4Enabled)'); then
    echo "Không đọc được $instance. Kiểm tra dự án, Cloud SQL Admin API và quyền truy cập." >&2
    exit 1
fi
read -r connection engine state policy ipv4 <<< "$info"
if [[ "$connection" != "$project:$region:$instance" || "$engine" != POSTGRES_* ]]; then
    echo "Cần PostgreSQL $instance ở $region. Kết quả hiện tại: $connection $engine." >&2
    exit 1
fi
if [[ "$state" != RUNNABLE || "$policy" != ALWAYS ]]; then
    echo "Cloud SQL chưa sẵn sàng ($state $policy). Kiểm tra Overview và thử lại khi máy đã chạy." >&2
    exit 1
fi
if [[ "${ipv4,,}" != true ]]; then
    echo "Cấu hình này cần Cloud SQL có IP công khai để kết nối qua Cloud SQL Auth Proxy." >&2
    exit 1
fi

echo "Cloud Run attendance | $region | Cloud SQL hiện có: $connection ($engine)"
echo "Hãy kiểm tra hạn dùng thử trong Overview. Cloud Run, build và lưu trữ có thể tính phí."
read -r -p "Nhập đúng Project ID để tiếp tục, hoặc Enter để hủy: " confirm
if [[ "$confirm" != "$project" ]]; then
    echo "Đã hủy."
    exit 1
fi

echo "1/4  Bật API và tạo tài khoản dịch vụ"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
    artifactregistry.googleapis.com sqladmin.googleapis.com secretmanager.googleapis.com \
    iam.googleapis.com iap.googleapis.com cloudresourcemanager.googleapis.com

for account in "$builder" "$runtime"; do
    if ! gcloud iam service-accounts describe "$account" >/dev/null 2>&1; then
        gcloud iam service-accounts create "${account%@*}"
    fi
done

grant_role() {
    gcloud projects add-iam-policy-binding "$project" --condition=None \
        --member="serviceAccount:$1" --role="$2" --quiet >/dev/null
}
grant_role "$builder" roles/run.builder
grant_role "$runtime" roles/cloudsql.client

echo "2/4  Chuẩn bị database attendance trong $instance"
if ! gcloud sql databases describe attendance --instance="$instance" >/dev/null 2>&1; then
    gcloud sql databases create attendance --instance="$instance"
fi

echo "3/4  Cấu hình kết nối qua Secret Manager"
users=$(gcloud sql users list --instance="$instance" --format='value(name)')
if ! gcloud secrets describe "$secret" >/dev/null 2>&1; then
    if grep -Fxq attendance <<< "$users"; then
        echo "Đã có tài khoản attendance nhưng thiếu secret. Kiểm tra Project ID." >&2
        exit 1
    fi
    printf 'host=/cloudsql/%s dbname=attendance user=attendance password=%s' \
        "$connection" "$(openssl rand -hex 32)" |
        gcloud secrets create "$secret" --replication-policy=automatic --data-file=-
fi
if ! grep -Fxq attendance <<< "$users"; then
    dsn=$(gcloud secrets versions access 1 --secret="$secret")
    gcloud sql users create attendance --instance="$instance" --password="${dsn##*password=}"
    unset dsn
fi
gcloud secrets add-iam-policy-binding "$secret" --member="serviceAccount:$runtime" \
    --role=roles/secretmanager.secretAccessor --quiet >/dev/null

echo "4/4  Build image và triển khai Cloud Run ở chế độ yêu cầu xác thực"
gcloud run deploy attendance --source=./app --region="$region" --quiet \
    --build-service-account="projects/$project/serviceAccounts/$builder" \
    --service-account="$runtime" --no-allow-unauthenticated \
    --set-cloudsql-instances="$connection" --set-secrets="DATABASE_URL=$secret:1" \
    --port=8000 --cpu=2 --memory=4Gi --timeout=3600 --max=1 --concurrency=40 \
    --execution-environment=gen2
gcloud run services describe attendance --region="$region" --format='value(status.url)'
echo "Tiếp theo, vào Cloud Run > attendance > Security, bật IAP và thêm email giáo viên."
