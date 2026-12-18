#!/usr/bin/env bash
# Run in Google Cloud Shell from the extracted package.
set -euo pipefail
cd "$(dirname "$0")"
trap 'echo "Lỗi ở dòng $LINENO. Xem thông báo phía trên. Cloud SQL có thể đang tính phí." >&2' ERR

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

echo "Dự án $project | Singapore | Cloud Run và Cloud SQL PostgreSQL 16 (db-g1-small, SSD 10 GB)"
echo "Có tính phí kể cả khi không mở web. Chỉ dùng dự án riêng cho ứng dụng này."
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

echo "2/4  Khởi tạo Cloud SQL, bước này có thể mất vài phút"
if ! gcloud sql instances describe "$instance" >/dev/null 2>&1; then
    gcloud sql instances create "$instance" --region="$region" --edition=ENTERPRISE \
        --database-version=POSTGRES_16 --tier=db-g1-small --availability-type=zonal \
        --storage-size=10GB --storage-type=SSD --backup-start-time=19:00 \
        --assign-ip --ssl-mode=ENCRYPTED_ONLY --quiet
fi
connection=$(gcloud sql instances describe "$instance" --format='value(connectionName)')
if [[ "$connection" != "$project:$region:$instance" ]]; then
    echo "Hãy kiểm tra lại dự án và khu vực của Cloud SQL." >&2
    exit 1
fi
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
