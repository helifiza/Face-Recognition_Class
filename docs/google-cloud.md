# Đưa AttendanceAI lên Google Cloud lần đầu

Bạn sẽ có một đường dẫn HTTPS dạng `https://…run.app/ui/`. Giáo viên dùng trình duyệt trên máy có camera và đăng nhập bằng tài khoản Google được bạn cho phép. Không cần mua tên miền, cài Docker hay cài Google Cloud CLI trên Windows.

**Hãy thử với dữ liệu mẫu trước.** Identity-Aware Proxy (IAP) kiểm soát ai được vào toàn bộ ứng dụng, kể cả API và WebSocket. Hiện mọi giáo viên được cấp quyền đều xem được tất cả lớp, có thể sửa hoặc xóa hồ sơ và đăng ký lại khuôn mặt. Nếu cần mỗi giáo viên chỉ quản lý lớp của mình, phải bổ sung phân quyền ở backend trước khi dùng dữ liệu thật.

## 1. Tạo dự án riêng và kiểm soát chi phí

1. Đăng nhập [Google Cloud Console](https://console.cloud.google.com/) bằng tài khoản quản trị của bạn. Mở [trang tạo dự án](https://console.cloud.google.com/projectcreate), đặt tên `Attendance Demo`. Nếu dùng Gmail cá nhân, chọn **No organization** khi có mục này. Bấm **Create**.
2. Chọn dự án vừa tạo ở thanh trên cùng. Ghi lại **Project ID**, ví dụ `attendance-demo-123456`. ID này khác tên hiển thị và dãy số Project number.
3. Mở [Billing](https://console.cloud.google.com/billing) → **My projects**. Liên kết dự án với tài khoản thanh toán của bạn. Nếu trường quản lý tài khoản, có thể cần quản trị viên hỗ trợ cấp quyền hoặc liên kết Billing.
4. Vào **Billing → Budgets & alerts → Create budget**, chọn đúng dự án, đặt ngân sách tháng và bật thông báo email. [Cảnh báo ngân sách không tự ngắt dịch vụ](https://docs.cloud.google.com/billing/docs/how-to/budgets).

**Có phát sinh phí.** Xem [bảng tính chi phí](https://cloud.google.com/products/calculator) trước bước 3. Cấu hình thử nghiệm ở Singapore (`asia-southeast1`) gồm các thành phần sau.

| Dịch vụ | Cấu hình và việc cần lưu ý |
| --- | --- |
| Cloud SQL | PostgreSQL 16 Enterprise, `db-g1-small`, một vùng sẵn sàng, SSD 10 GB ban đầu, sao lưu hằng ngày. Máy CSDL chạy liên tục dù không mở web. |
| Cloud Run | 2 vCPU, 4 GiB RAM, tối đa 1 instance, co về 0 khi rảnh. Tab đang kết nối WebSocket có thể giữ instance hoạt động và tính phí. |
| Cloud Build, Artifact Registry, Cloud Storage, Secret Manager | Build từ mã nguồn, lưu image chứa model, tệp build và thông tin kết nối. Có thể có phí lưu trữ và sử dụng. |

## 2. Tải một tệp từ Windows lên Cloud Shell

Tệp đã chuẩn bị trên máy này là **`D:\Face-Recognition_Class\attendance-gcp.tar.gz`**. Giữ nguyên tệp nén. Gói chứa mã ứng dụng, ba tệp model và script triển khai. Không có cơ sở dữ liệu, thư mục `data` hay `.env` trên máy của bạn. Hệ thống sẽ bắt đầu với CSDL trống.

1. Tại Google Cloud Console, kiểm tra dự án đã chọn. Bấm biểu tượng **>_ Activate Cloud Shell** ở góc trên bên phải. Chọn **Continue** và **Authorize** khi được hỏi. Chờ khung dòng lệnh hiện ở dưới.
2. Trên thanh công cụ **của Cloud Shell**, bấm **⋮ → Upload → File**. Chọn `attendance-gcp.tar.gz`, giữ thư mục đích mặc định là thư mục nhà (`~`). Chờ tải xong theo [hướng dẫn tải tệp](https://docs.cloud.google.com/shell/docs/uploading-and-downloading-files).
3. Dán các lệnh sau vào **Cloud Shell**. Các lệnh này chỉ kiểm tra dự án và tệp.

```bash
gcloud config get-value project
ls -lh ~/attendance-gcp.tar.gz
```

Nếu ID bị trống hoặc khác bước 1, thay `PROJECT_ID_CUA_BAN` bằng ID thực trong lệnh dưới rồi kiểm tra lại.

```bash
gcloud config set project PROJECT_ID_CUA_BAN
```

## 3. Triển khai

Chạy nguyên khối sau trong Cloud Shell. Mỗi lần giải nén sẽ dùng một thư mục mới để tránh lẫn các tệp cũ.

```bash
work=$(mktemp -d "$HOME/attendance.XXXXXX") &&
tar -xzf ~/attendance-gcp.tar.gz -C "$work" &&
cd "$work" &&
bash deploy.sh
```

Đọc tên dự án và cấu hình hiện ra. **Nhập lại Project ID** rồi nhấn Enter khi bạn sẵn sàng tạo tài nguyên tính phí. Enter để trống sẽ hủy. Giữ cửa sổ mở cho tới khi hoàn thành cả 4 bước. Việc tạo Cloud SQL và build các thư viện Python có thể mất nhiều phút.

Script tạo tài khoản dịch vụ riêng cho build và ứng dụng. Mật khẩu CSDL được tạo ngẫu nhiên và chuỗi kết nối được lưu trong Secret Manager. Cloud Run kết nối [qua socket Cloud SQL](https://docs.cloud.google.com/sql/docs/postgres/connect-run). Không thêm `0.0.0.0/0` vào **Authorized networks**. Backend tự khởi tạo bảng và [pgvector](https://docs.cloud.google.com/sql/docs/postgres/extensions). Không cần tự chạy SQL.

Khi thấy URL dạng `https://…run.app`, lưu lại URL. Trước khi hoàn tất bước 4, mở bằng trình duyệt có thể trả **403**. Giữ chế độ yêu cầu xác thực.

## 4. Bật đăng nhập Google và cấp quyền cho giáo viên

1. Mở [Cloud Run](https://console.cloud.google.com/run) → **Services → attendance → Security**. Chọn **Require authentication → Identity-Aware Proxy (IAP)**, lưu thay đổi. Khi được hỏi, cho phép Console cấp Cloud Run Invoker cho tài khoản dịch vụ của IAP.
2. Trong **Security → Identity-Aware Proxy → Edit policy**, nếu dùng Gmail cá nhân, dự án không thuộc tổ chức hoặc giáo viên ngoài tổ chức, chọn **Configure in IAP** nếu được yêu cầu. Chọn **Configure consent screen**, nhập tên ứng dụng, email hỗ trợ và email liên hệ của bạn. Chọn **External**. Quay lại IAP, chọn **Auto generate credentials** rồi **Save**. Nếu Google Auth Platform đang ở chế độ **Testing**, thêm email thử nghiệm tại **Audience → Test users** khi cần. Danh sách này không thay thế quyền IAP.
3. Quay lại **Cloud Run → attendance → Security → IAP → Edit policy**. Thêm email của bạn trước, sau đó từng email Google của giáo viên. Nếu giao diện yêu cầu chọn vai trò, chọn **IAP-secured Web App User** (`roles/iap.httpsResourceAccessor`) trên dịch vụ `attendance`. Bấm **Save**. Giáo viên chỉ cần quyền này, không cần quyền Owner hoặc Editor của dự án.
4. Không chọn **Allow public access** và không cấp quyền cho `allUsers` hay `allAuthenticatedUsers`. Đối chiếu [hướng dẫn IAP chính thức](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run), đặc biệt mục **No org** hoặc **Outside org** nếu dùng Gmail cá nhân.

## 5. Kiểm tra trước khi chia sẻ

- Đăng nhập bằng email đã được thêm. Mở URL Cloud Run kèm `/health` ở cuối. Kết quả mong đợi là `{"status":"ok"}`. Bước này kiểm tra kết nối CSDL.
- Mở `/ui/`, tạo một sinh viên thử, một học phần và một buổi học đúng ngày giờ Việt Nam. Thêm sinh viên vào học phần. Cho phép camera khi trình duyệt hỏi. Thử đăng ký khuôn mặt với người tự nguyện rồi mở buổi học và thử điểm danh.
- Mở một trình duyệt khác với email giáo viên được cấp quyền để kiểm tra đồng bộ. Trong cửa sổ riêng tư, đăng nhập bằng tài khoản chưa được cấp quyền và xác nhận cả `/ui/` lẫn `/students` đều bị chặn. Chỉ chia sẻ URL sau khi kiểm tra xong.
- Thử số camera thực tế trước khi dùng đồng thời nhiều lớp. Ứng dụng chia sẻ bộ nhớ đệm và sự kiện trong một tiến trình, đồng thời tuần tự hóa một số bước nhận diện. Cấu hình giới hạn một instance để giữ đồng bộ. Chưa có số liệu bảo đảm nhiều camera 30 FPS chạy đồng thời.

### Khi gặp lỗi

| Hiện tượng | Cách xử lý |
| --- | --- |
| Không thấy tệp | Chạy `ls -lh ~` trong Cloud Shell, kiểm tra tên và nơi tải lên. |
| Billing hoặc permission denied | Kiểm tra Project ID, Billing và quyền tạo dịch vụ. Nếu vừa tạo tài khoản dịch vụ, chờ vài phút để quyền có hiệu lực rồi chạy lại `bash deploy.sh` trong cùng thư mục. |
| Build hoặc khởi động thất bại | Xem **Cloud Build → History** và **Cloud Run → attendance → Logs**. Nếu Cloud SQL đã được tạo, chi phí vẫn có thể phát sinh. |
| 403 sau khi bật IAP | Kiểm tra tài khoản Google đang đăng nhập, quyền IAP ở đúng dịch vụ và cấu hình External. Thử cửa sổ riêng tư. |
| Camera hoặc cập nhật trực tiếp bị ngắt | Kiểm tra quyền camera, tải lại trang, đăng nhập lại rồi mở quét. [Cloud Run giới hạn mỗi kết nối WebSocket tối đa 60 phút](https://docs.cloud.google.com/run/docs/triggering/websockets). [IAP kiểm tra quyền khi mở kết nối](https://docs.cloud.google.com/iap/docs/sessions-howto). |

Nếu cần hỗ trợ, chỉ chia sẻ phần báo lỗi đã che email, dữ liệu cá nhân, mật khẩu, token và chuỗi kết nối.

## 6. Tạm dừng, cập nhật và kết thúc thử nghiệm

- Khi nghỉ thử nghiệm, đóng các tab ứng dụng. Vào **Cloud SQL → Instances → attendance-db → Stop**. Khi dùng lại, bấm **Start** và đợi SQL sẵn sàng. [Dừng Cloud SQL vẫn có phí lưu trữ và địa chỉ IP](https://docs.cloud.google.com/sql/docs/postgres/start-stop-restart-instance). Web sẽ không phục vụ được khi CSDL dừng.
- Khi kết thúc hẳn, xuất và kiểm tra bản sao lưu cần giữ. Nếu dự án chỉ dành cho bản thử này, vào **IAM & Admin → Settings → Shut down** sau khi kiểm tra lại Project ID. Thao tác này ảnh hưởng đến toàn bộ tài nguyên và dữ liệu của dự án. Kiểm tra Billing sau đó.
- Muốn đóng gói bản cập nhật, chạy lệnh dưới đây trong **PowerShell tại thư mục dự án trên Windows**. Tải bản mới lên Cloud Shell, kiểm tra đúng tên tệp và lặp lại bước 3 với cùng Project ID, Cloud SQL đang chạy. Kiểm tra lại quyền IAP. Không triển khai giữa buổi điểm danh vì kết nối có thể gián đoạn.

```powershell
.\.venv\Scripts\python.exe deploy\google-cloud\package.py
```

Gói dùng Dockerfile của dự án và bổ sung bước sao chép, thử nạp model khi build. Khi đóng gói lại, cần có `models/yolov5n-face.onnx`, `models/yolov5n-face.onnx.data` và `models/buffalo_l/w600k_r50.onnx`. Các tệp này được Git bỏ qua. Giữ gói tải lên và kho chứa image ở chế độ riêng tư.
