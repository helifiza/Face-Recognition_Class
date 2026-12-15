# AttendanceAI — giao diện kết nối FastAPI

Chạy từ thư mục gốc dự án:

```powershell
.venv\Scripts\python.exe -m uvicorn src.main:app --reload
```

Database PostgreSQL/pgvector phải đang chạy (`docker compose up -d db`).
Mở **http://localhost:8000/ui/**. Không mở `index.html` trực tiếp vì UI dùng ES modules
và gọi API cùng origin. Không cần cài npm packages hoặc build frontend.
Chạy toàn bộ bằng Docker: `docker compose up --build -d`.

## Tổ chức mã

| Đường dẫn | Trách nhiệm |
| --- | --- |
| `index.html` | Khung ứng dụng, sidebar, topbar, vùng nội dung |
| `app.js` | Điều hướng, khởi tạo màn hình, đồng bộ toàn cục, theme |
| `css/base.css` | Biến màu, reset, typography, form cơ bản |
| `css/layout.css` | Sidebar, lưới, responsive |
| `css/components.css` | Card, bảng, camera, thông báo, biểu đồ |
| `js/api.js` | Fetch JSON/multipart, phân trang, timeout, lỗi FastAPI |
| `js/state.js` | Dữ liệu chung, trạng thái kết nối, đồng bộ |
| `js/realtime-camera.js` | Quét trực tiếp qua WebSocket, hiển thị hướng dẫn và giải phóng camera |
| `js/session-records.js` | Tải điểm danh, polling và loại bỏ phản hồi buổi cũ |
| `js/ui.js` | Thông báo, nhãn trạng thái, bảng, kết quả liveness |
| `js/utils.js` | Escape HTML, ngày giờ, đối chiếu sĩ số, xuất CSV |
| `js/views/` | Tổng quan, sinh viên, học phần, đăng ký, điểm danh, báo cáo, cài đặt |
| `tests/` | Kiểm thử bằng Node test runner |

Mỗi view nhận `(root, navigate, options)` và trả các hàm vòng đời khi cần:
`refresh()` cập nhật dữ liệu, `reload()` tải lại dữ liệu riêng,
`canLeave()` chặn chuyển màn hình khi đang lưu, `destroy()` giải phóng tài nguyên.
Không gắn event handler inline vào HTML; dữ liệu người dùng được escape trước khi hiển thị.

## Các luồng đã nối backend

- Sinh viên: `GET/POST /students`; `face_registered` lấy từ database.
- Học phần: `GET/POST /courses`, `GET/POST /enrollments`.
- Buổi học: `GET/POST /sessions`, `PATCH /sessions/{id}/status`.
- Đăng ký mặt qua `/ws/students/{id}/register`. Hệ thống gộp 5 mẫu ArcFace và bỏ qua kiểm tra rPPG khi đăng ký.
- Điểm danh qua `/ws/sessions/{id}/attendance`. Giao diện đồng bộ kết quả qua `/ws/events` và tải danh sách từ `GET /sessions/{id}/attendance`.
- Báo cáo: đối chiếu danh sách học phần và bản ghi điểm danh; xuất dữ liệu đang lọc ra CSV.
- Mục **Cài đặt** đang tạm khóa. Đường dẫn `#settings` chuyển về **Tổng quan**. Giao diện vẫn dùng `GET /config` để lấy cấu hình công khai.

Camera cần localhost/HTTPS, quyền truy cập và chế độ 640×480 / 30 FPS. UI gửi dữ liệu
trực tiếp qua WebSocket và không ghi âm. Khi điểm danh, backend so khớp khuôn mặt rồi mới kiểm tra rPPG/liveness.
`COLLECTING`, `FAKE`, `UNKNOWN` không được UI coi là điểm danh thành công.

Không có đăng nhập giả hoặc dữ liệu điểm danh lưu trong localStorage. Backend hiện chưa
có xác thực, vì vậy cổng mở trực tiếp. Theme sáng/tối là tùy chọn duy nhất lưu trong trình duyệt.
Khi mất kết nối, UI báo lỗi và giữ dữ liệu của lần đồng bộ gần nhất. Báo cáo chỉ cho xuất
khi đã tải thành công; chỉ tính vắng khi buổi đóng và đối chiếu với sĩ số hiện tại.

## Kiểm thử

Từ thư mục gốc dự án:

```powershell
node --test src/face-recognition-attendance-ui/tests/*.test.js
.venv\Scripts\python.exe -m unittest src.test_backend src.test_ui -v
```

Hoặc `npm test` tại thư mục UI (Node 22+). Test Python cần `requirements-dev.txt`.
Xem README gốc để chạy bài kiểm thử PostgreSQL có rollback dữ liệu thử.

Kiểm tra đăng ký và điểm danh trên trình duyệt tại
`http://localhost:8000/ui/tests/browser/registration.html`.
Các bài kiểm tra dùng DOM thật với camera, WebSocket và API giả lập để kiểm tra
chế độ quét trực tiếp, đổi sinh viên, hiển thị kết quả và mở/đóng buổi học.
