"""Realtime WebSocket packet decoding, face tracking, enrollment quality, and rPPG state machine."""
from dataclasses import dataclass, field
import struct
import cv2
import numpy as np
from ..vector_database import cosine_similarity, normalize
from .rppg_liveness import PulseGate, roi_boxes, skin_rgb

PACKET_KEYFRAME = 1
PACKET_SKIN_ROI = 2
HEADER_KEYFRAME = struct.Struct("<B7xd")      # type(1), 7 reserved bytes, float64 timestamp_s
HEADER_SKIN_ROI = struct.Struct("<BBHId")     # type(1), grid(1), blocks(2), seq(4), float64 timestamp_s

STREAM_FPS = 30.0
PULSE_WINDOW_FRAMES = 120
PULSE_STRIDE_FRAMES = 15
STREAM_MAX_HISTORY = PULSE_WINDOW_FRAMES + 48 - 1  # 167 frames: bit-identical trailing POS overlap-add.
STREAM_GAP_TOLERANCE = 1.6 / STREAM_FPS            # Tolerate 1 dropped browser VSync frame (~86ms max gap).
MIN_LIVE_WINDOWS = 3
MAX_LIVE_WINDOWS = 6
REGISTRATION_TARGET_SAMPLES = 5


def decode_jpeg_frame(jpeg_bytes: bytes, expected_shape=(480, 640)):
    """Decode JPEG/WebP/PNG bytes into a validated BGR frame."""
    if not jpeg_bytes or len(jpeg_bytes) > 2 * 1024 * 1024:
        raise ValueError("Invalid keyframe payload size")
    buffer = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    frame = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("Unable to decode keyframe image")
    if expected_shape and frame.shape[:2] != expected_shape:
        raise ValueError(f"Keyframe must be {expected_shape[1]}x{expected_shape[0]}")
    return frame


def parse_ws_packet(payload: bytes):
    """Parse binary WebSocket packets from the browser realtime engine.

    Packet 0x01 (Keyframe): 16-byte header + compressed 640x480 image bytes.
    Packet 0x02 (Lossless Skin-ROI Spatial Sums): 16-byte header + N x (sumR, sumG, sumB, count) float32.
    """
    if not payload or len(payload) < 16:
        raise ValueError("Realtime binary packet is too short")
    packet_type = payload[0]
    if packet_type == PACKET_KEYFRAME:
        _, timestamp = HEADER_KEYFRAME.unpack_from(payload, 0)
        if not np.isfinite(timestamp) or timestamp < 0:
            raise ValueError("Keyframe timestamp must be non-negative and finite")
        return {"type": "keyframe", "timestamp": float(timestamp), "image_bytes": payload[16:]}
    if packet_type == PACKET_SKIN_ROI:
        _, grid, block_count, seq, timestamp = HEADER_SKIN_ROI.unpack_from(payload, 0)
        if not np.isfinite(timestamp) or timestamp < 0:
            raise ValueError("ROI timestamp must be non-negative and finite")
        if block_count < 3 or block_count > 192 or len(payload) != 16 + block_count * 16:
            raise ValueError("Invalid ROI block payload length")
        blocks = np.frombuffer(payload, dtype="<f4", offset=16).reshape(block_count, 4)
        if not np.isfinite(blocks).all():
            raise ValueError("ROI blocks must contain finite values")
        rgb_sums = blocks[:, :3].astype(np.float64)
        counts = blocks[:, 3].astype(np.float64)
        total_pixels = float(counts.sum())
        if np.any(counts < 0) or np.any(rgb_sums < 0) or total_pixels < 100:
            raise ValueError("ROI blocks must contain valid positive pixel counts")
        rgb_mean = rgb_sums.sum(axis=0) / total_pixels
        if np.any(rgb_mean <= 0) or np.any(rgb_mean > 255.5):
            raise ValueError("ROI spatial RGB mean is out of range")
        return {
            "type": "roi",
            "timestamp": float(timestamp),
            "seq": int(seq),
            "grid": int(grid),
            "rgb": rgb_mean,
            "total_pixels": total_pixels,
        }
    raise ValueError(f"Unsupported realtime packet type: {packet_type}")


def pack_keyframe_packet(timestamp: float, image_bytes: bytes) -> bytes:
    """Helper for tests and Python clients."""
    return HEADER_KEYFRAME.pack(PACKET_KEYFRAME, float(timestamp)) + bytes(image_bytes)


def pack_roi_packet(timestamp: float, frame: np.ndarray, bbox, *, grid: int = 4, seq: int = 0) -> bytes:
    """Losslessly pack forehead and cheek ROI pixel sums from a BGR frame into Packet 0x02."""
    boxes = roi_boxes(bbox, frame.shape)
    rows = []
    for rx1, ry1, rx2, ry2 in boxes:
        roi_rgb = frame[ry1:ry2, rx1:rx2, ::-1]
        rh, rw = roi_rgb.shape[:2]
        ys = np.linspace(0, rh, grid + 1, dtype=int)
        xs = np.linspace(0, rw, grid + 1, dtype=int)
        for gy in range(grid):
            for gx in range(grid):
                cell = roi_rgb[ys[gy]:ys[gy + 1], xs[gx]:xs[gx + 1]]
                count = cell.shape[0] * cell.shape[1]
                sums = cell.sum(axis=(0, 1), dtype=np.float64) if count else np.zeros(3)
                rows.append((float(sums[0]), float(sums[1]), float(sums[2]), float(count)))
    arr = np.asarray(rows, dtype="<f4")
    return HEADER_SKIN_ROI.pack(PACKET_SKIN_ROI, grid, len(rows), seq, float(timestamp)) + arr.tobytes()


def box_iou(box_a, box_b) -> float:
    a = np.asarray(box_a, dtype=np.float64)
    b = np.asarray(box_b, dtype=np.float64)
    lo = np.maximum(a[:2], b[:2])
    hi = np.minimum(a[2:], b[2:])
    inter = float(np.maximum(hi - lo, 0.0).prod())
    area_a = float(np.maximum(a[2:] - a[:2], 0.0).prod())
    area_b = float(np.maximum(b[2:] - b[:2], 0.0).prod())
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _serialize_box(box):
    return [round(float(v), 2) for v in box]


def _serialize_landmarks(landmarks):
    return [[round(float(x), 2), round(float(y), 2)] for x, y in landmarks]


class RealtimeRegistrationSession:
    """Multi-frame live face quality gate and averaged ArcFace template builder."""

    def __init__(self, target_samples: int = REGISTRATION_TARGET_SAMPLES):
        self.target_samples = target_samples
        self.armed = True
        self.reset_streak()

    def reset_streak(self):
        self.previous_box = None
        self.embeddings: list[np.ndarray] = []

    def arm(self):
        self.armed = True
        self.reset_streak()

    def process_frame(self, pipeline, frame: np.ndarray, timestamp: float):
        faces = pipeline.detect(frame)
        if not faces:
            self.reset_streak()
            return {
                "type": "status",
                "state": "NO_FACE",
                "armed": self.armed,
                "progress": 0,
                "target": self.target_samples,
                "message": "Đưa khuôn mặt vào giữa khung hình để đăng ký.",
            }
        if len(faces) > 1:
            self.reset_streak()
            return {
                "type": "status",
                "state": "MULTIPLE_FACES",
                "armed": self.armed,
                "faces_count": len(faces),
                "bboxes": [_serialize_box(box) for box, _ in faces],
                "progress": 0,
                "target": self.target_samples,
                "message": "Chỉ để đúng một khuôn mặt trong khung hình khi đăng ký.",
            }

        box, landmarks = faces[0]
        h, w = frame.shape[:2]
        bw, bh = float(box[2] - box[0]), float(box[3] - box[1])
        base = {
            "type": "status",
            "armed": self.armed,
            "bbox": _serialize_box(box),
            "landmarks": _serialize_landmarks(landmarks),
            "target": self.target_samples,
        }
        if not self.armed:
            return {
                **base,
                "state": "COMPLETED",
                "progress": self.target_samples,
                "message": "Đã lưu mẫu khuôn mặt. Bấm “Thu thêm mẫu” hoặc chọn sinh viên khác để tiếp tục.",
            }
        if min(bw, bh) < 84:
            self.reset_streak()
            return {
                **base,
                "state": "TOO_FAR",
                "progress": 0,
                "message": "Khuôn mặt hơi nhỏ — vui lòng tiến lại gần camera hơn.",
            }
        margin = 14
        if box[0] < margin or box[1] < margin or box[2] > w - margin or box[3] > h - margin:
            self.reset_streak()
            return {
                **base,
                "state": "OFF_CENTER",
                "progress": 0,
                "message": "Căn khuôn mặt vào giữa khung hướng dẫn, tránh sát mép.",
            }
        try:
            mean_rgb = skin_rgb(frame, box)
        except ValueError:
            self.reset_streak()
            return {**base, "state": "TOO_FAR", "progress": 0, "message": "Vùng khuôn mặt quá nhỏ."}
        luminance = float(0.299 * mean_rgb[0] + 0.587 * mean_rgb[1] + 0.114 * mean_rgb[2])
        if luminance < 30 or luminance > 245:
            self.reset_streak()
            return {
                **base,
                "state": "BAD_LIGHTING",
                "progress": 0,
                "message": "Ánh sáng chưa phù hợp (quá tối hoặc bị lóa). Hãy điều chỉnh ánh sáng.",
            }
        if self.previous_box is not None and box_iou(box, self.previous_box) < 0.62:
            self.reset_streak()
            self.previous_box = box.copy()
            return {
                **base,
                "state": "MOVING",
                "progress": 0,
                "message": "Khuôn mặt đang di chuyển — hãy giữ yên trong giây lát.",
            }

        embedding = pipeline.embed(frame, landmarks)
        if self.embeddings and cosine_similarity(self.embeddings[0], embedding) < 0.78:
            self.reset_streak()
            return {
                **base,
                "state": "MOVING",
                "progress": 0,
                "message": "Góc mặt thay đổi mạnh — hãy nhìn thẳng và giữ yên.",
            }
        self.previous_box = box.copy()
        self.embeddings.append(embedding)
        progress = len(self.embeddings)
        if progress < self.target_samples:
            return {
                **base,
                "state": "CAPTURING",
                "progress": progress,
                "message": f"Đang thu mẫu khuôn mặt chuẩn ({progress}/{self.target_samples})… Giữ yên.",
            }

        centroid = normalize(np.mean(np.stack(self.embeddings, axis=0), axis=0))
        self.armed = False
        self.reset_streak()
        return {
            **base,
            "state": "READY_TO_SAVE",
            "progress": self.target_samples,
            "embedding": centroid,
            "samples_used": self.target_samples,
            "timestamp": timestamp,
        }


@dataclass
class RealtimeAttendanceTracker:
    """Per-stream face tracker, identity matcher, and 30 FPS lossless POS/PulseGate state machine."""

    fps: float = STREAM_FPS
    reverify_interval_s: float = 1.2
    raw_box: np.ndarray | None = None
    smoothed_box: np.ndarray | None = None
    landmarks: np.ndarray | None = None
    missed_keyframes: int = 0
    state: str = "NO_FACE"
    match: dict | None = None
    last_embed_time: float = -999.0
    last_keyframe_rgb: np.ndarray | None = None
    last_keyframe_time: float = -999.0
    last_roi_time: float | None = None
    roi_packets_since_push: int = 0
    checked_in_student_id: str | None = None
    gate: PulseGate = field(
        default_factory=lambda: PulseGate(
            fps=STREAM_FPS, max_history=STREAM_MAX_HISTORY, gap_tolerance=STREAM_GAP_TOLERANCE
        )
    )

    def reset_track(self):
        self.raw_box = None
        self.smoothed_box = None
        self.landmarks = None
        self.missed_keyframes = 0
        self.state = "NO_FACE"
        self.match = None
        self.last_embed_time = -999.0
        self.last_keyframe_rgb = None
        self.last_keyframe_time = -999.0
        self.last_roi_time = None
        self.roi_packets_since_push = 0
        self.checked_in_student_id = None
        self.gate = PulseGate(
            fps=self.fps, max_history=STREAM_MAX_HISTORY, gap_tolerance=STREAM_GAP_TOLERANCE
        )

    def reset_pulse_only(self):
        self.last_roi_time = None
        self.roi_packets_since_push = 0
        self.gate = PulseGate(
            fps=self.fps, max_history=STREAM_MAX_HISTORY, gap_tolerance=STREAM_GAP_TOLERANCE
        )

    def process_keyframe(self, pipeline, frame: np.ndarray, timestamp: float, *,
                         match_fn, is_enrolled_fn, get_existing_attendance_fn):
        """Run YOLOv5-Face + conditional ArcFace on a 5 Hz keyframe."""
        faces = pipeline.detect(frame)
        if not faces:
            self.missed_keyframes += 1
            if self.missed_keyframes >= 2:
                self.reset_track()
            return {
                "type": "frame_state",
                "state": "NO_FACE",
                "message": "Đưa khuôn mặt vào khung hướng dẫn để điểm danh tự động.",
            }

        self.missed_keyframes = 0
        ranked = sorted(
            faces,
            key=lambda item: float(max(0.0, item[0][2] - item[0][0]) * max(0.0, item[0][3] - item[0][1])),
            reverse=True,
        )
        primary_box, primary_landmarks = ranked[0]
        pw, ph = float(primary_box[2] - primary_box[0]), float(primary_box[3] - primary_box[1])
        primary_area = max(1.0, pw * ph)

        # Reject competing foreground faces while tolerating small distant passersby.
        if len(ranked) > 1:
            second_box = ranked[1][0]
            sw, sh = float(second_box[2] - second_box[0]), float(second_box[3] - second_box[1])
            if min(sw, sh) >= 68 and (sw * sh) >= 0.45 * primary_area:
                self.reset_pulse_only()
                self.state = "MULTIPLE_FACES"
                return {
                    "type": "frame_state",
                    "state": "MULTIPLE_FACES",
                    "bboxes": [_serialize_box(b) for b, _ in ranked[:4]],
                    "message": "Phát hiện nhiều khuôn mặt gần camera — vui lòng đứng từng người.",
                }

        if min(pw, ph) < 72:
            self.reset_pulse_only()
            self.state = "TOO_FAR"
            return {
                "type": "frame_state",
                "state": "TOO_FAR",
                "bbox": _serialize_box(primary_box),
                "landmarks": _serialize_landmarks(primary_landmarks),
                "message": "Khuôn mặt ở quá xa — vui lòng tiến lại gần camera hơn.",
            }

        if self.raw_box is None or box_iou(primary_box, self.raw_box) < 0.45:
            self.reset_track()
            self.raw_box = primary_box.copy()
            self.smoothed_box = primary_box.copy()
        else:
            iou = box_iou(primary_box, self.raw_box)
            alpha = 0.40 if iou > 0.85 else 0.75
            self.smoothed_box = alpha * primary_box + (1.0 - alpha) * self.smoothed_box
            self.raw_box = primary_box.copy()
        self.landmarks = primary_landmarks.copy()

        need_embed = (
            self.match is None
            or self.state in ("NO_FACE", "UNKNOWN", "TOO_FAR", "MULTIPLE_FACES")
            or (timestamp - self.last_embed_time) >= self.reverify_interval_s
        )
        if need_embed:
            vector = pipeline.embed(frame, primary_landmarks)
            self.last_embed_time = timestamp
            candidate = match_fn(vector)
            if candidate is None:
                self.match = None
                self.checked_in_student_id = None
                self.reset_pulse_only()
                self.state = "UNKNOWN"
                return {
                    "type": "frame_state",
                    "state": "UNKNOWN",
                    "bbox": _serialize_box(self.smoothed_box),
                    "landmarks": _serialize_landmarks(self.landmarks),
                    "liveness": {"status": "NOT_CHECKED", "bpm": None, "snr_db": None},
                    "message": "Không nhận ra sinh viên — kiểm tra việc đăng ký khuôn mặt.",
                }
            # If the face in front of the camera changed identity mid-track, reset pulse history!
            if self.match is not None and candidate["student_id"] != self.match["student_id"]:
                self.checked_in_student_id = None
                self.reset_pulse_only()
            self.match = candidate

        student_id = self.match["student_id"]
        if not is_enrolled_fn(student_id):
            self.reset_pulse_only()
            self.state = "UNENROLLED"
            return {
                "type": "frame_state",
                "state": "UNENROLLED",
                "bbox": _serialize_box(self.smoothed_box),
                "landmarks": _serialize_landmarks(self.landmarks),
                "match": self.match,
                "message": f"{self.match['full_name']} ({student_id}) chưa được thêm vào học phần này.",
            }

        # Only skip POS liveness during the immediate post-check-in cooldown for a face track
        # that was ALREADY verified REAL moments ago. Returning visits must pass POS liveness
        # first so a static photo of an already-present student is still caught as FAKE.
        existing = get_existing_attendance_fn(student_id)
        if existing is not None and self.checked_in_student_id == student_id:
            self.reset_pulse_only()
            self.state = existing.get("status") if isinstance(existing, dict) and existing.get("status") else "PRESENT"
            return {
                "type": "frame_state",
                "state": self.state,
                "bbox": _serialize_box(self.smoothed_box),
                "landmarks": _serialize_landmarks(self.landmarks),
                "match": self.match,
                "attendance": existing,
                "message": f"Đã xác nhận điểm danh cho {self.match['full_name']}! Mời sinh viên tiếp theo.",
            }

        try:
            self.last_keyframe_rgb = skin_rgb(frame, self.smoothed_box)
            self.last_keyframe_time = timestamp
            rois = [list(r) for r in roi_boxes(self.smoothed_box, frame.shape)]
        except ValueError:
            self.reset_pulse_only()
            self.state = "TOO_FAR"
            return {
                "type": "frame_state",
                "state": "TOO_FAR",
                "bbox": _serialize_box(self.smoothed_box),
                "message": "Khuôn mặt quá nhỏ để trích xuất tín hiệu mạch.",
            }

        self.state = "VERIFYING_LIVENESS"
        live = self.gate.live_decision(min_windows=MIN_LIVE_WINDOWS, max_windows=MAX_LIVE_WINDOWS)
        return {
            "type": "frame_state",
            "state": "VERIFYING_LIVENESS",
            "bbox": _serialize_box(self.smoothed_box),
            "landmarks": _serialize_landmarks(self.landmarks),
            "roi_boxes": rois,
            "match": self.match,
            "liveness": live,
            "message": f"Đang xác thực tín hiệu mạch cho {self.match['full_name']}… Giữ yên ({int(live['progress'] * 100)}%).",
        }

    def process_roi_sample(self, rgb: np.ndarray, timestamp: float):
        """Ingest a 30 Hz lossless skin-ROI sample while in VERIFYING_LIVENESS."""
        if self.state != "VERIFYING_LIVENESS" or self.match is None or self.smoothed_box is None:
            return None
        if self.last_roi_time is not None and timestamp <= self.last_roi_time:
            return None
        # Cross-check against recent server-decoded keyframe RGB to block synthetic spoofed packets.
        if (self.last_keyframe_rgb is not None
                and abs(timestamp - self.last_keyframe_time) <= 0.6
                and float(np.max(np.abs(rgb - self.last_keyframe_rgb))) > 28.0):
            self.reset_pulse_only()
            return {
                "type": "pulse_progress",
                "student_id": self.match["student_id"],
                "liveness": self.gate.live_decision(min_windows=MIN_LIVE_WINDOWS, max_windows=MAX_LIVE_WINDOWS),
                "reset_reason": "ROI_MISMATCH",
            }

        self.last_roi_time = timestamp
        with np.errstate(all="ignore"):
            self.gate.update(rgb, timestamp)
        self.roi_packets_since_push += 1
        decision = self.gate.live_decision(min_windows=MIN_LIVE_WINDOWS, max_windows=MAX_LIVE_WINDOWS)
        if decision["status"] in ("REAL", "FAKE"):
            self.roi_packets_since_push = 0
            return {"type": "liveness_final", "match": self.match, "liveness": decision}
        if self.roi_packets_since_push >= 5:
            self.roi_packets_since_push = 0
            return {
                "type": "pulse_progress",
                "student_id": self.match["student_id"],
                "match": self.match,
                "liveness": decision,
            }
        return None
