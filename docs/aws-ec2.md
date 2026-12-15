# Đưa AttendanceAI lên AWS EC2 từ Windows

Dành cho bản demo trên **một máy Ubuntu mới**, dùng dữ liệu thử. EC2 chạy FastAPI, giao diện và PostgreSQL/pgvector. ngrok cấp tên miền HTTPS và yêu cầu đăng nhập Google cho cả giao diện, API và kết nối WebSocket. Máy cá nhân có thể tắt sau khi triển khai.

Ứng dụng chưa phân quyền. Người qua được bước đăng nhập có thể quản lý toàn bộ dữ liệu. Giới hạn ở tài khoản Google của người demo. Dữ liệu đi qua ngrok, nên hãy dùng dữ liệu thử và chỉ quét khuôn mặt khi được đồng ý. Việc khóa menu Cài đặt chỉ tác động đến giao diện.

## 1. Tạo máy trong AWS Console

1. Mở [AWS](https://aws.amazon.com/free/), bật MFA cho tài khoản và kiểm tra **Billing and Cost Management → Credits** hoặc số credit còn lại trên trang chủ. [EC2 Free Tier](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-free-tier-usage.html) cho tài khoản mới đủ điều kiện có thời hạn tối đa 6 tháng hoặc đến khi dùng hết credit. Cấu hình bên dưới vẫn tiêu hao credit. Kiểm tra giá theo vùng và tạo cảnh báo [AWS Budgets](https://console.aws.amazon.com/billing/home#/budgets) nếu dùng gói trả phí. Cảnh báo không tự dừng máy.
2. Chọn **Singapore (ap-southeast-1) → EC2 → Instances → Launch instances**. Đặt tên `attendance-demo`. Chọn Ubuntu Server 24.04 LTS của Canonical, **64-bit (x86)**, `m7i-flex.large` (2 vCPU, 8 GiB RAM) nếu có sẵn và phù hợp ngân sách. Đây là cấu hình thử cho một camera. Cần đo thực tế trước khi tăng số camera.
3. Trong **Key pair**, tạo `attendance-key`, RSA, định dạng `.pem`. Giữ khóa riêng trên Windows, ví dụ trong thư mục Downloads. Không gửi khóa lên EC2 hoặc Git.
4. Trong **Network settings**, dùng VPC mặc định, subnet công cộng, **Auto-assign public IP → Enable**. Tạo Security Group chỉ có một quy tắc inbound **SSH, TCP 22, My IP**. Giữ outbound mặc định. ngrok chủ động kết nối ra ngoài nên không cần mở inbound 80, 443, 8000, 5432 hay 15432.
5. Chọn ổ gốc **40 GiB gp3**, bật mã hóa, kiểm tra chi phí rồi bấm **Launch instance**. Đợi trạng thái Running và các kiểm tra sức khỏe đạt. Sao chép **Public IPv4 address**.

Xem [hướng dẫn tạo EC2](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/tutorial-launch-a-test-ec2-instance.html) và [cấu hình SSH](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/connection-prereqs-general.html).

## 2. Đóng gói và gửi từ Windows PowerShell

Đổi IP ví dụ bên dưới thành IPv4 của EC2. Nếu khóa ở chỗ khác, sửa `$Key`. Chạy các lệnh trong cùng cửa sổ PowerShell.

```powershell
Set-Location D:\Face-Recognition_Class
$Key = "$HOME\Downloads\attendance-key.pem"
$Server = "ubuntu@203.0.113.10"
$Bundle = Join-Path $env:TEMP "attendance-ec2.tar.gz"
ssh -i $Key $Server "mkdir -p ~/attendance"
```

Lần đầu kết nối, đối chiếu fingerprint với **EC2 → Instances → Actions → Monitor and troubleshoot → Get system log → BEGIN SSH HOST KEY FINGERPRINTS** trước khi xác nhận. Sau khi lệnh trên thành công, chạy tiếp.

```powershell
tar -czf $Bundle --exclude=__pycache__ --exclude=*.pyc --exclude=.env --exclude=*.pem --exclude=*.key Dockerfile compose.yaml requirements.txt .dockerignore src docs/aws models/yolov5n-face.onnx models/yolov5n-face.onnx.data models/buffalo_l/w600k_r50.onnx
if ($LASTEXITCODE -ne 0) { throw "Khong dong goi duoc du an" }
tar -tf $Bundle
```

Kiểm tra danh sách tệp trước khi gửi. Gói dùng mã nguồn trong thư mục hiện tại, gồm cả thay đổi chưa commit và 3 tệp model. Không mang theo thư mục `data/`, database trên máy cá nhân hay tệp `.env`. VM mới sẽ có database trống.

```powershell
scp -i $Key $Bundle "${Server}:attendance/app.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "SCP failed" }
ssh -i $Key $Server
```

## 3. Cài Docker trên EC2 và kiểm tra ứng dụng

Từ đây chạy **trong phiên SSH Ubuntu**, không chạy trong PowerShell. Các gói sau dùng kho Ubuntu 24.04, bao gồm [docker-compose-v2](https://packages.ubuntu.com/noble/docker-compose-v2).

```bash
cd ~/attendance
tar -xzf app.tar.gz
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2 curl openssl nano
sudo systemctl enable --now docker
sudo docker compose version
```

Tạo mật khẩu ngẫu nhiên một lần trước khi chạy database mới. Giữ nguyên `.env` và volume PostgreSQL khi cập nhật. Nếu đã có database mà mất tệp này, hãy khôi phục đúng mật khẩu trước khi chạy.

```bash
if [ ! -e .env ]; then
  (umask 077 && printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)" > .env)
fi
grep -Eq '^POSTGRES_PASSWORD=.+$' .env && sudo docker compose up -d --build
sudo docker compose ps
```

Đợi PostgreSQL và FastAPI khởi động. Chỉ làm bước 4 sau khi ba phép thử sau thành công.

```bash
curl -fsS --retry 12 --retry-connrefused --retry-delay 3 http://127.0.0.1:8000/health
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/ui/
sudo docker compose exec -T backend python -c 'from src.core.face_pipeline import get_pipeline; get_pipeline(); print("Models OK")'
```

Kết quả lần lượt là `{"status":"ok"}`, `200` và `Models OK`. Lệnh cuối kiểm tra riêng việc nạp YOLO và ArcFace vì `/health` chỉ kiểm tra kết nối database. Nếu lỗi, xem `sudo docker compose logs --tail=80 db backend`.

## 4. Cấp link HTTPS và khóa theo email Google

1. Đăng ký [ngrok](https://dashboard.ngrok.com/signup). Mở [Your Authtoken](https://dashboard.ngrok.com/get-started/your-authtoken). Gói miễn phí cấp một tên miền cố định, có [giới hạn lưu lượng và lượt đăng nhập](https://ngrok.com/docs/pricing-limits/free-plan-limits).
2. Trên EC2, tạo bản cấu hình riêng từ mẫu. Trong Nano, thay đúng `replace-me@example.invalid` bằng Gmail của bạn, giữ nguyên dấu nháy và toán tử `!=`. Lưu bằng Ctrl+O, Enter, Ctrl+X. Tệp này chỉ chứa email và quy tắc, không chứa token.

```bash
cd ~/attendance
cp -n docs/aws/ngrok-policy.example.yml ngrok-policy.yml
nano ngrok-policy.yml
chmod 644 ngrok-policy.yml
```

3. Chạy đoạn sau một lần. Dán token khi thấy lời nhắc rồi Enter. Nội dung dán không hiện trên màn hình.

```bash
if ! grep -q '^NGROK_AUTHTOKEN=' .env; then
  read -rsp 'ngrok authtoken: ' token
  echo
  if [ -n "$token" ]; then printf 'NGROK_AUTHTOKEN=%s\n' "$token" >> .env; fi
  unset token
fi
chmod 600 .env
```

4. Bật dịch vụ ngrok tùy chọn. Cấu hình tự trỏ đến `backend:8000` trên mạng Docker. Không cần cài ngrok trên Windows, mua domain hoặc tạo Route 53. Tránh chia sẻ nội dung `.env` hay kết quả `docker compose config` có chứa bí mật.

```bash
sudo docker compose -f compose.yaml -f docs/aws/compose.ngrok.yaml up -d ngrok
sudo docker compose -f compose.yaml -f docs/aws/compose.ngrok.yaml logs --tail=40 ngrok
```

Lấy URL HTTPS trên dòng `started tunnel` hoặc trong [ngrok Dashboard](https://dashboard.ngrok.com/endpoints). Mở URL kèm `/ui/`, ví dụ `https://ten-duoc-cap.ngrok-free.app/ui/`. Có thể cần bấm **Visit Site** ở trang cảnh báo của gói miễn phí.

Tham khảo [ngrok Docker](https://ngrok.com/docs/using-ngrok-with/docker), [OAuth theo email](https://ngrok.com/docs/gateway/traffic-policy/examples/oauth-protection) và [WebSocket](https://ngrok.com/docs/gateway/endpoints/http).

## 5. Kiểm tra trước khi demo

- Mở cửa sổ riêng tư, truy cập `/ui/` và `/students` trên tên miền ngrok. Khi chưa đăng nhập, cả hai phải yêu cầu Google trước khi trả nội dung ứng dụng. Tài khoản khác email đã cấu hình phải nhận 403. Nếu truy cập được trái phép, dừng ngrok ngay theo bước 6.
- Đăng nhập đúng tài khoản. Chờ **Trực tuyến · Realtime**. Trong DevTools → Network → WS, kiểm tra `/ws/events` có mã 101.
- Dùng hồ sơ thử, tạo học phần, thêm sinh viên vào học phần và tạo buổi theo giờ Việt Nam. Đăng ký khuôn mặt trên thiết bị được phép, cấp quyền camera cho trang HTTPS, mở buổi đúng giờ rồi thử điểm danh. Kiểm tra kết quả trong Báo cáo.
- Nếu có lỗi, xem `sudo docker compose logs --tail=80 backend`. Nếu OAuth hết phiên, tải lại trang và đăng nhập lại. Nếu ngrok báo 502, kiểm tra lại bước 3. Nếu sửa email, chạy `sudo docker compose -f compose.yaml -f docs/aws/compose.ngrok.yaml up -d --force-recreate ngrok`.

## 6. Sau buổi demo

Để ngắt link nhưng vẫn giữ ứng dụng chạy trên EC2, dùng lệnh sau.

```bash
cd ~/attendance
sudo docker compose -f compose.yaml -f docs/aws/compose.ngrok.yaml stop ngrok
```

Để giảm chi phí, chọn **EC2 → Instances → Instance state → Stop instance**. Thoát SSH hay chỉ tắt Docker vẫn để máy chạy. [EBS và một số tài nguyên khác vẫn tính phí khi máy dừng](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-instance-lifecycle.html).

Khi bật lại, kiểm tra IPv4 mới và cập nhật `$Server`. Nếu đổi mạng, cập nhật quy tắc SSH My IP. Các container đang chạy khi tắt máy sẽ tự khởi động lại theo `unless-stopped`. Nếu đã chủ động dừng ngrok, chạy lại lệnh `up -d ngrok` ở bước 4. Không tạo lại mật khẩu. Trước khi chọn **Terminate**, sao lưu dữ liệu cần giữ và kiểm tra ổ đĩa nào sẽ bị xóa. Tránh `docker compose down -v` vì sẽ xóa volume database.
