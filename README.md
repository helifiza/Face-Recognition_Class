# Face-Recognition_Class

Ứng dụng điểm danh lớp học gồm UI AttendanceAI, backend FastAPI chạy CPU và PostgreSQL/pgvector.
UI được phục vụ cùng backend tại `/ui/`, gọi API cùng origin và không cần bước build frontend.

## Cấu trúc

```text
src/
  config.py                # Đường dẫn, DATABASE_URL, ngưỡng cosine
  database.py              # Schema entities: sinh viên, học phần, buổi học, điểm danh
  vector_database.py       # Schema vectors: vector(512), cosine, HNSW
  schemas.py               # Kiểm tra dữ liệu API
  main.py                  # FastAPI và khởi tạo database
  events.py                # Event Hub WebSocket đa luồng và bộ đệm vector/buổi học trên RAM
  video_api.py             # Đăng ký mặt và nhận diện từ video clip (REST)
  realtime_api.py          # Cổng WebSocket Realtime: sự kiện, đăng ký mặt, điểm danh 30 FPS
  core/
    face_pipeline.py       # YOLOv5-Face ONNX → ROI → ArcFace ONNX
    pos.py                 # Algorithm 1 POS: chuẩn hóa, chiếu, tuning, overlap-add
    rppg_liveness.py       # ROI và quy tắc chất lượng của ứng dụng, tách khỏi POS
    realtime_tracker.py    # Giao thức gói nhị phân, theo dõi khuôn mặt/ROI, gộp mẫu đăng ký
  test_backend.py
  test_pos.py
  test_realtime.py         # Kiểm thử WebSocket Realtime, giao thức ROI và model ONNX thật
  test_ui.py               # Kiểm thử tích hợp UI/API và luồng PostgreSQL
  face-recognition-attendance-ui/
    index.html             # Khung trang và điều hướng
    app.js                 # Khởi tạo, chuyển màn hình, đồng bộ dữ liệu & kết nối /ws/events
    styles.css             # Entry point CSS
    css/                   # Tokens, bố cục, thành phần giao diện
    js/
      api.js               # HTTP, phân trang, multipart video, lỗi API
      state.js             # Dữ liệu dùng chung từ backend
      events.js            # Kết nối WebSocket sự kiện toàn hệ thống và tự kết nối lại
      realtime-camera.js   # Luồng camera 30 FPS, đóng gói nhị phân Keyframe + ROI, HUD Canvas
      camera.js            # Quay/tải video clip dự phòng, giải phóng webcam
      session-records.js   # Đồng bộ điểm danh tức thời qua WebSocket + polling dự phòng
      ui.js                # Thành phần hiển thị và thông báo
      utils.js             # Ngày giờ, báo cáo và CSV
      views/               # Từng màn hình chức năng độc lập
    tests/                 # Kiểm thử JavaScript, không cần npm install
models/
data/
compose.yaml
Dockerfile
requirements.txt
```

## Chạy backend

Mở Docker Desktop, đợi Engine hoạt động, rồi chạy tại thư mục dự án:

```powershell
docker compose up --build -d
```

Những lần khởi động sau dùng `docker compose up -d`; chỉ thêm `--build` khi sửa mã nguồn,
giao diện, requirements hoặc Dockerfile. Dừng hệ thống bằng `docker compose stop`.

InsightFace kéo theo `opencv-python`, nên requirements chỉ dùng bản OpenCV này để tránh
cài đồng thời với `opencv-python-headless` (hai gói dùng chung module `cv2`). Dockerfile
cài các thư viện hệ thống OpenCV cần và kiểm tra import backend/căn chỉnh mặt ngay lúc build.
Nếu image cũ báo thiếu `libxcb.so.1` hoặc `libGL.so.1`, dựng lại bằng
`docker compose up --build -d backend` để áp dụng Dockerfile mới.

Giao diện: http://localhost:8000/ (chuyển tới `/ui/`).
Swagger API: http://localhost:8000/docs. Health: http://localhost:8000/health.

Hoặc chạy Python trên máy và chỉ dùng Docker cho database:

```powershell
docker compose up -d db
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn src.main:app --reload
```

## Sử dụng giao diện

1. **Sinh viên**: tạo hồ sơ sinh viên, tìm kiếm và xem trạng thái đăng ký khuôn mặt.
2. **Học phần & buổi học**: tạo học phần, thêm sinh viên vào học phần, tạo lịch học.
3. **Đăng ký khuôn mặt**: mặc định ở chế độ **Realtime (WebSocket)** — chọn sinh viên đang hoạt động, bấm **Bắt đầu quét Realtime**, hệ thống vẽ khung dẫn hướng trực tiếp, tự động kiểm tra chất lượng và gộp 5 mẫu ArcFace chuẩn trong ~1 giây để lưu vào cơ sở dữ liệu mà không cần quay/tải file (vẫn có tab **Quay / tải video** dự phòng). Đăng ký không chạy rPPG/liveness và không đo BPM/SNR.
4. **Điểm danh**: chọn buổi, bấm **Mở điểm danh**, mặc định ở chế độ **Realtime (Tự động)** — bấm **Bắt đầu quét Realtime**, camera hoạt động liên tục: nhận diện danh tính trong `< 0,3 giây` trên bộ đệm RAM và trích xuất tín hiệu mạch POS không nén ở 30 FPS để tự động ghi nhận điểm danh sau ~5 giây (3 cửa sổ mạch hợp lệ có BPM trung bình `> 70`) mà sinh viên không cần bấm nút. Mọi kết quả điểm danh, đăng ký mặt và thay đổi trạng thái buổi học đều được đẩy tức thời qua `/ws/events` tới tất cả màn hình đang mở (Tổng quan, Sinh viên, Học phần, Điểm danh, Báo cáo). Bấm **Đóng buổi học** khi kết thúc (camera Kiosk tự động dừng ngay).
5. **Báo cáo**: chọn học phần/buổi, lọc trạng thái và xuất CSV có hỗ trợ tiếng Việt.
   Chỉ đánh dấu vắng khi buổi đã đóng; buổi chưa đóng hiển thị **Chưa điểm danh**.

Mở UI qua FastAPI, không mở trực tiếp `index.html` bằng `file://`.
Camera cần `localhost` hoặc HTTPS, quyền camera và thiết bị hỗ trợ 640×480 / 30 FPS.
Giao diện có chế độ sáng/tối, bố cục di động, thông báo khi mất kết nối và nút làm mới dữ liệu.
Dữ liệu nghiệp vụ lưu trong PostgreSQL; chỉ lựa chọn sáng/tối lưu trong trình duyệt.

Backend hiện chưa có xác thực/phân quyền nên UI vào trực tiếp cổng quản lý, không dùng màn hình
đăng nhập mô phỏng của bản mẫu. Giữ môi trường sử dụng nội bộ. Cài đặt ngưỡng nhận diện trên
UI chỉ đọc từ `/config`; thay `SIM_THRESHOLD` trên backend để điều chỉnh.

## Model và định dạng video

Đặt model vào các đường dẫn sau trước khi gọi API khuôn mặt:

```text
models/yolov5n-face.onnx
models/buffalo_l/w600k_r50.onnx
```

Adapter hiện sử dụng **ONNX trên CPU**. File `.pt` trong sơ đồ cần export từ
[YOLOv5-Face](https://github.com/deepcam-cn/yolov5-face) thành ONNX có đầu vào
`[1,3,640,640]`, đầu ra đã decode `[1,N,16]`: xywh, objectness, 10 tọa độ landmark,
class probability. Không tương thích tự động với YOLO phổ thông hoặc graph có NMS tích hợp.
ArcFace dùng model recognition của buffalo_l, đầu vào RGB 112×112 đã căn chỉnh theo
5 landmarks, chuẩn hóa `(pixel - 127.5)/127.5`, đầu ra 512 chiều chuẩn hóa L2.
Model được nạp khi gọi API video lần đầu; các API quản lý lớp chạy được khi chưa có model.

Upload MP4/WebM (hoặc MOV nếu OpenCV hỗ trợ codec), kích thước 640×480, tốc độ cố định 30 FPS,
tối đa 300 frames và 20 MB. UI ưu tiên WebM/VP8 cho video quay bằng MediaRecorder,
có thể dùng MP4 nếu trình duyệt hỗ trợ. Với WebM, backend kiểm tra nhịp khoảng 30 FPS bằng
trung bình khoảng cách timestamp (loại khoảng gián đoạn dài khi ước lượng FPS), giới hạn
thời lượng 10 giây và đưa timestamp thực vào PulseGate
để reset khi mất khung hình; không dùng giá trị FPS=1000 mà OpenCV có thể báo từ timebase WebM.
Backend vẫn kiểm tra định dạng, kích thước và nhịp khung hình thực tế;
nếu thiết bị/trình duyệt tạo clip không đạt, UI hiển thị lỗi để quay lại hoặc tải clip phù hợp.
Một video chỉ chứa một khuôn mặt liên tục. Backend từ chối mất mặt, nhiều mặt hoặc
bbox thay đổi mạnh. Theo dõi bằng IoU là cơ chế đơn giản, chưa bảo đảm danh tính liên tục.
Webcam mở trên trình duyệt; server chỉ xử lý clip gửi lên. UI tắt camera sau khi quay
và khi chuyển màn hình; không ghi âm.

Phần trích tín hiệu trong `src/core/pos.py` triển khai **Algorithm 1, trang 7** của
Wang et al., *Algorithmic Principles of Remote-PPG*,
[DOI 10.1109/TBME.2016.2609282](https://doi.org/10.1109/TBME.2016.2609282).
Đã đối chiếu trực tiếp bản PDF người dùng cung cấp, không lấy các bước hậu xử lý của toolbox
làm thuật toán gốc. Ánh xạ từng bước như sau:

| Bước trong Algorithm 1 | Triển khai |
| --- | --- |
| 1: Khởi tạo `H` | Mảng 0 có N phần tử |
| 3: Spatial averaging | Trung bình từng pixel RGB trong vùng da được chọn, trước khi gọi `pos_signal` |
| 4: Cửa sổ `m → n` | Trượt đúng 1 khung; xử lý cả cửa sổ đầu và cuối đủ độ dài |
| 5: Temporal normalization | Chia mỗi kênh cho trung bình thời gian của kênh đó trong cửa sổ |
| 6: Projection | Ma trận `[[0, 1, -1], [-2, 1, 1]]` trên thứ tự RGB |
| 7: Tuning | `h = S1 + std(S1)/std(S2) * S2` |
| 8: Overlap-add | Cộng `h - mean(h)` vào `H[m:n]`, không chia số lần chồng |

Theo mục V.C, trang 9, cửa sổ POS dài **1,6 giây**: 32 khung ở 20 FPS; hệ thống
30 FPS dùng **48 khung**. Với FPS lẻ, chuyển sang số khung nguyên bằng cách làm tròn lên.
POS không dùng band-pass, detrending, làm trơn hay chuẩn hóa biên độ đầu ra; đây là chủ ý
của mục IV.B. Nếu trung bình kênh hoặc `std(S2)` bằng 0, công thức không xác định:
hàm báo `POSUndefinedError`, không tự thay mẫu số bằng epsilon hay tạo tín hiệu thay thế.

**Ranh giới với ứng dụng:** Algorithm 1 chỉ trả tín hiệu `H`, không định nghĩa SNR,
BPM hay `REAL/FAKE`. Sau khi xử lý hết clip, ứng dụng trả `REAL` nếu **trung bình cộng của tất cả
các lần đo BPM hợp lệ lớn hơn 70**. Mỗi cửa sổ đo được tính đúng một lần, kể cả những lần đo
trước khi video bị ngắt quãng. Cửa sổ chưa đo được BPM không tham gia tính trung bình.
API trả về giá trị trung bình chưa làm tròn trong `bpm` và số lần đo trong `bpm_count`.
Trung bình bằng hoặc dưới 70 trả `FAKE`. SNR của lần đo hợp lệ cuối chỉ dùng để tham khảo.
`PulseGate` đánh giá 120 khung liên tục đầu tiên, sau đó cập nhật mỗi 15 khung. Phổ Welch dùng FFT
ít nhất 2048 điểm. Nếu năng lượng trong dải đo dưới `1e-12` thì không trả số BPM.
SNR được ước lượng quanh đỉnh và họa âm ±0,15 Hz. Khoảng cách timestamp lệch quá nửa
chu kỳ khung hình sẽ bắt đầu lại quá trình thu mẫu. Mỗi lần đánh giá
trích POS trên toàn bộ chuỗi RGB liên tục đã nhận rồi lấy 120 mẫu cuối của `H`; cửa sổ
đánh giá này không phải độ dài cửa sổ POS và không bỏ phần overlap từ đầu chuỗi.
Miền tìm đỉnh BPM của ứng dụng là **40–240 BPM** (2/3–4 Hz), lấy theo miền nhịp mạch
được thảo luận ở mục V.C; đây là miền tìm kiếm phổ, không phải bộ lọc trong POS.
Khi POS không xác định, ứng dụng từ chối chất lượng với `reason=POS_UNDEFINED`,
`bpm=null`, `snr_db=null` thay vì hiển thị chỉ số suy đoán.

SNR trong mục V.B của paper dùng **PPG/ECG tham chiếu** để xác định vị trí hai họa âm.
Hệ thống không có tín hiệu tham chiếu đó: `snr_db` hiện tại là ước lượng của ứng dụng,
không phải SNR đánh giá giống hệt paper. Vùng trán/hai má hiện có cũng là lựa chọn ROI của
ứng dụng, chưa phải bước chọn pixel da bằng OC-SVM trong thí nghiệm của paper.
Nên gửi clip 5–10 giây để có đủ 120 khung liên tục. Luồng điểm danh kiểm tra video và phát hiện
khuôn mặt, trích embedding ArcFace rồi so khớp trước. Chỉ khi khớp sinh viên thuộc học phần
mới tính rPPG/SNR từ các mẫu RGB của cùng video và ghi điểm danh nếu kết quả cuối là `REAL`.
Không khớp trả `UNKNOWN`, với `liveness.status=NOT_CHECKED` và BPM/SNR là `null`.
`COLLECTING`/`FAKE` trả cả sinh viên đã khớp và chỉ số tín hiệu, nhưng không ghi điểm danh.
Log điểm danh theo thứ tự `MATCH` → `CHECK_LIVENESS` → `LIVENESS` → `RESULT`;
không khớp có `SKIP_LIVENESS` và không chạy PulseGate. Các mẫu RGB chỉ giữ trong bộ nhớ
của yêu cầu; không cần giải mã hay chạy YOLO hai lần trên cùng video.
Đăng ký khuôn mặt chỉ kiểm tra video và khuôn mặt rồi trích/lưu embedding ArcFace;
không lấy mẫu RGB và không chạy POS/PulseGate. Phản hồi có `liveness.status=NOT_CHECKED`,
`bpm=null`, `snr_db=null`; mẫu mới lưu các cột BPM/SNR là NULL.
Các yêu cầu video 640×480, khoảng 30 FPS, tối đa 10 giây/300 khung và 20 MB vẫn áp dụng;
phải đọc được ít nhất một khung và có đúng một khuôn mặt liên tục.
`FAKE` ở đây nghĩa là phép đo không xác định hoặc BPM trung bình không vượt 70.
Chỉ lõi POS ở trên được đối chiếu Algorithm 1; toàn bộ hệ thống không phải bản tái lập
thí nghiệm của paper và chưa tích hợp trực tiếp rPPG-Toolbox/PhysNet.
Tín hiệu mạch trong video phát lại có thể vượt qua kiểm tra; chưa được kiểm định chống giả mạo.
Chưa đo tốc độ, độ chính xác hoặc các mức tiết kiệm CPU nêu trong hình.

## API và trình tự sử dụng

1. `POST /students`: tạo sinh viên (`student_id`, `full_name`, tùy chọn `class_name`, `faculty`, `email`).
2. `POST /courses`: tạo học phần (`course_id`, `course_name`, tùy chọn `lecturer`).
3. `POST /enrollments`: thêm sinh viên vào học phần (`student_id`, `course_id`).
4. `POST /sessions`: tạo buổi học (`course_id`, `session_date`, `start_time`, `end_time`, tùy chọn `room`).
5. `POST /students/{student_id}/face`: multipart field `video`, đăng ký vector sau khi video/khuôn mặt hợp lệ; bỏ qua rPPG/liveness.
6. `PATCH /sessions/{session_id}/status`: JSON `{"status":"OPEN"}` để mở điểm danh.
7. `POST /sessions/{session_id}/recognize`: multipart field `video`, nhận diện và ghi điểm danh.
8. `GET /sessions/{session_id}/attendance`: xem kết quả; đổi status `CLOSED` khi kết thúc.
9. `WS /ws/events`: kênh WebSocket đồng bộ tức thời mọi thay đổi nghiệp vụ (`student_*`, `course_created`, `enrollment_created`, `session_*`, `face_registered`, `attendance_recorded`, `spoofing_alert`).
10. `WS /ws/students/{student_id}/register`: kênh WebSocket nhận luồng keyframe nhị phân, kiểm định chất lượng khuôn mặt trực tiếp và tự động lưu vector ArcFace trung bình của 5 khung chuẩn.
11. `WS /ws/sessions/{session_id}/attendance`: kênh WebSocket kết hợp keyframe `~5,5 Hz` (phát hiện YOLO + so khớp ArcFace trên RAM + làm mượt bbox) và gói tổng không gian 48 ô ROI vùng da không nén `30 Hz` (bảo toàn 100% trung bình không gian bước 3 của Algorithm 1 POS trên bộ đệm trượt 167 khung mà không chịu nhiễu nén video).

Trong màn hình **Sinh viên**, bấm **Sửa** để đổi họ tên, lớp, khoa, email hoặc trạng thái;
mã sinh viên được giữ cố định. **Hủy sửa** quay lại biểu mẫu thêm mới.
`PATCH /students/{student_id}` nhận các trường cần sửa; có thể gửi `null` để xóa lớp,
khoa hoặc email. `full_name` và `status` không được rỗng/null.

**Xóa** yêu cầu xác nhận và gọi `DELETE /students/{student_id}` (thành công: HTTP 204).
Chỉ xóa sinh viên chưa có lịch sử điểm danh hoặc cảnh báo; mẫu khuôn mặt và đăng ký học phần
liên quan được xóa cùng trong database. Nếu đã có lịch sử, API trả HTTP 409: dùng **Sửa →
Ngừng hoạt động** để ngừng nhận diện và giữ lại lịch sử. Có thể chuyển lại **Hoạt động** sau đó.

Có `GET /students`, `/courses`, `/sessions`, `/enrollments` và `POST /vectors/search`
(`embedding`: 512 số hữu hạn, `limit`: 1–100) để kiểm tra tìm kiếm.
API tìm vector không ghi điểm danh. Vector rỗng, vector zero, NaN/Infinity bị từ chối.
Các API danh sách hỗ trợ `limit` (1–500), `offset`; UI tự tải hết các trang.
`GET /students` bổ sung `face_registered`; `GET /sessions` bổ sung `course_name`,
`attendance_count`, `enrolled_count`; `GET /enrollments` có bộ lọc `course_id` tùy chọn.
`GET /config` trả cấu hình nhận diện/video công khai, không trả thông tin kết nối database.
Cosine similarity = `1 - (embedding <=> query_vector)`, chỉ mục HNSW dùng
`vector_cosine_ops` theo [pgvector](https://github.com/pgvector/pgvector).
HNSW là tìm kiếm gần đúng; cần đánh giá recall và hiệu chỉnh ngưỡng với dữ liệu thực tế.

Nhận diện tìm sinh viên ACTIVE có vector gần nhất; ngưỡng mặc định `SIM_THRESHOLD=0.75`.
Chỉ ghi nếu sinh viên thuộc học phần và buổi đang OPEN. Khóa duy nhất
`(session_id, student_id)` chống ghi trùng kể cả request đồng thời. Trả `UNKNOWN` khi
không đạt ngưỡng, `ALREADY_PRESENT` khi đã điểm danh. Trạng thái OPEN/CLOSED do người vận hành
điều khiển, chưa tự áp giờ học hay phân loại đi muộn. Báo cáo UI đối chiếu với danh sách
học phần hiện tại, chưa có snapshot sĩ số theo thời điểm buổi học.

## Kiểm thử

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m unittest src.test_pos src.test_backend src.test_ui src.test_realtime -v
node --test src/face-recognition-attendance-ui/tests/*.test.js
```

Để kiểm tra thêm luồng API với PostgreSQL/pgvector đang chạy:

```powershell
$env:ATTENDANCE_TEST_DB = '1'
.venv\Scripts\python.exe -m unittest src.test_ui.DatabaseFlowTests -v
Remove-Item Env:ATTENDANCE_TEST_DB
```

Test database dùng transaction rollback để không lưu sinh viên/học phần/điểm danh thử.
Phần phân tích video và kết quả nhận diện được giả lập trong bài kiểm thử này; cần dùng
video khuôn mặt thật để đánh giá pipeline/model và chất lượng rPPG.

