"""Unit and WebSocket integration tests for realtime sync, registration, and POS attendance."""
import unittest
from unittest.mock import MagicMock, patch
import cv2
from fastapi.testclient import TestClient
import numpy as np

from pgvector import Vector
from .config import ARCFACE_ONNX, YOLO_FACE_ONNX
from .core.face_pipeline import get_pipeline
from .core.realtime_tracker import (
    RealtimeAttendanceTracker,
    RealtimeRegistrationSession,
    STREAM_MAX_HISTORY,
    pack_keyframe_packet,
    pack_roi_packet,
    parse_ws_packet,
)
from .core.rppg_liveness import PulseGate, skin_rgb
from .events import runtime_cache
from .main import app
from .vector_database import normalize


def _make_jpeg_frame(bgr=(110, 130, 160), shape=(480, 640, 3)) -> tuple[np.ndarray, bytes]:
    frame = np.full(shape, bgr, dtype=np.uint8)
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
    assert ok
    return frame, encoded.tobytes()


class StreamingPulseTests(unittest.TestCase):
    def setUp(self):
        runtime_cache.invalidate_all()

    def test_bounded_history_matches_unbounded_pos_bit_for_bit(self):
        rng = np.random.default_rng(7)
        unbounded = PulseGate(fps=30.0)
        streaming = PulseGate(fps=30.0, max_history=STREAM_MAX_HISTORY)
        with patch("builtins.print"):
            for i in range(420):
                t = i / 30.0
                pulse = np.sin(2 * np.pi * 1.35 * t)
                noise = rng.normal(0, 0.04, size=3)
                rgb = np.array([155.0, 130.0, 120.0]) * (1.0 + pulse * np.array([0.002, 0.009, 0.004])) + noise
                out_a = unbounded.update(rgb, t)
                out_b = streaming.update(rgb, t)
                self.assertLessEqual(len(streaming.pos_samples), STREAM_MAX_HISTORY)
                self.assertEqual(out_a["status"], out_b["status"])
                if out_a["bpm"] is not None:
                    self.assertEqual(out_a["bpm"], out_b["bpm"])
                    self.assertEqual(out_a["snr_db"], out_b["snr_db"])
        self.assertEqual(len(unbounded.measurements), len(streaming.measurements))
        self.assertGreater(streaming.finish()["bpm"], 75.0)
        self.assertEqual(streaming.live_decision(min_windows=3)["status"], "REAL")

    def test_roi_packet_preserves_exact_pixel_weighted_skin_rgb(self):
        rng = np.random.default_rng(99)
        frame = rng.integers(40, 220, size=(480, 640, 3), dtype=np.uint8)
        bbox = [180, 110, 410, 390]
        expected = skin_rgb(frame, bbox)
        raw = pack_roi_packet(1.25, frame, bbox, grid=4, seq=12)
        parsed = parse_ws_packet(raw)
        self.assertEqual(parsed["type"], "roi")
        self.assertAlmostEqual(parsed["timestamp"], 1.25)
        self.assertEqual(parsed["seq"], 12)
        np.testing.assert_allclose(parsed["rgb"], expected, rtol=1e-6, atol=1e-4)

    def test_malformed_binary_packets_are_rejected(self):
        for bad in (b"", b"short", bytes([99]) + b"\x00" * 20, bytes([2, 4, 3, 0]) + b"\x00" * 12):
            with self.assertRaises(ValueError):
                parse_ws_packet(bad)


class RealtimeWebSocketTests(unittest.TestCase):
    def setUp(self):
        runtime_cache.invalidate_all()
        self.client = TestClient(app)

    def test_events_websocket_pushes_rest_mutations_across_threads(self):
        with patch("src.main.get_conn") as connection:
            conn = connection.return_value.__enter__.return_value
            conn.execute.return_value.fetchone.return_value = {
                "student_id": "SV100",
                "full_name": "Nguyen Van Realtime",
                "status": "ACTIVE",
            }
            with self.client.websocket_connect("/ws/events") as ws:
                hello = ws.receive_json()
                self.assertEqual(hello["type"], "connected")
                ws.send_json({"type": "ping"})
                self.assertEqual(ws.receive_json()["type"], "pong")

                resp = self.client.post("/students", json={"student_id": "SV100", "full_name": "Nguyen Van Realtime"})
                self.assertEqual(resp.status_code, 201)
                pushed = ws.receive_json()
                self.assertEqual(pushed["type"], "student_created")
                self.assertEqual(pushed["student_id"], "SV100")

    @patch("src.realtime_api.add_embedding")
    @patch("src.realtime_api.get_pipeline")
    @patch("src.realtime_api.get_conn")
    def test_realtime_registration_validates_quality_and_saves_averaged_embedding(
        self, connection, get_pipe, save_embedding
    ):
        conn = connection.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.return_value = {
            "student_id": "SV01",
            "full_name": "Tran Thi A",
            "class_name": "CNTT1",
            "status": "ACTIVE",
        }
        pipeline = MagicMock()
        get_pipe.return_value = pipeline
        base_vec = normalize(np.linspace(0.1, 1.0, 512))
        pipeline.embed.return_value = base_vec
        save_embedding.return_value = {"embedding_id": 88, "student_id": "SV01", "created_at": "2026-12-07T10:00:00Z"}

        _, jpeg = _make_jpeg_frame((110, 135, 165))
        good_face = (np.array([210.0, 120.0, 430.0, 380.0]), np.full((5, 2), 260.0))
        small_face = (np.array([290.0, 210.0, 340.0, 265.0]), np.full((5, 2), 310.0))

        with self.client.websocket_connect("/ws/events") as events_ws, \
                self.client.websocket_connect("/ws/students/SV01/register") as ws:
            self.assertEqual(events_ws.receive_json()["type"], "connected")
            ready = ws.receive_json()
            self.assertEqual(ready["type"], "ready")
            self.assertEqual(ready["target"], 5)

            # 1. No face
            pipeline.detect.return_value = []
            ws.send_bytes(pack_keyframe_packet(0.0, jpeg))
            self.assertEqual(ws.receive_json()["state"], "NO_FACE")

            # 2. Multiple faces rejected during registration
            pipeline.detect.return_value = [good_face, good_face]
            ws.send_bytes(pack_keyframe_packet(0.2, jpeg))
            self.assertEqual(ws.receive_json()["state"], "MULTIPLE_FACES")

            # 3. Face too small / too far
            pipeline.detect.return_value = [small_face]
            ws.send_bytes(pack_keyframe_packet(0.4, jpeg))
            self.assertEqual(ws.receive_json()["state"], "TOO_FAR")

            # 4. Five stable centered frames -> auto-saves averaged embedding
            pipeline.detect.return_value = [good_face]
            for step in range(1, 5):
                ws.send_bytes(pack_keyframe_packet(0.4 + step * 0.2, jpeg))
                msg = ws.receive_json()
                self.assertEqual(msg["state"], "CAPTURING")
                self.assertEqual(msg["progress"], step)

            ws.send_bytes(pack_keyframe_packet(1.4, jpeg))
            done = ws.receive_json()
            self.assertEqual(done["type"], "registered")
            self.assertEqual(done["embedding_id"], 88)
            self.assertEqual(done["samples_used"], 5)
            self.assertEqual(done["liveness"]["status"], "NOT_CHECKED")
            save_embedding.assert_called_once()

            # Event bus received face_registered push
            pushed = events_ws.receive_json()
            self.assertEqual(pushed["type"], "face_registered")
            self.assertEqual(pushed["student_id"], "SV01")

            # Disarmed after completion; does not save duplicate until re-armed
            ws.send_bytes(pack_keyframe_packet(1.6, jpeg))
            self.assertEqual(ws.receive_json()["state"], "COMPLETED")
            self.assertEqual(save_embedding.call_count, 1)

            ws.send_json({"type": "arm"})
            self.assertEqual(ws.receive_json()["type"], "armed")

    @patch("src.realtime_api.get_pipeline")
    @patch("src.realtime_api.get_conn")
    def test_realtime_attendance_checks_in_live_pulse_and_tolerates_distant_passerby(
        self, connection, get_pipe
    ):
        student_vec = normalize(np.ones(512, dtype=np.float32))
        pipeline = MagicMock()
        get_pipe.return_value = pipeline
        primary_box = np.array([210.0, 120.0, 430.0, 380.0])
        distant_passerby = np.array([20.0, 40.0, 70.0, 95.0])  # Tiny background face (< 45% area)
        landmarks = np.full((5, 2), 260.0)
        pipeline.detect.return_value = [(primary_box, landmarks), (distant_passerby, landmarks)]
        pipeline.embed.return_value = student_vec

        # Mock DB queries for cache loading and transactional attendance insert
        session_row = {"session_id": 7, "course_id": "CS101", "status": "OPEN"}
        inserted_log = {
            "log_id": 501,
            "session_id": 7,
            "student_id": "SV01",
            "status": "PRESENT",
            "similarity": 1.0,
            "check_time": "2026-12-07T08:05:00Z",
        }

        def execute_sql(query, params=None):
            res = MagicMock()
            text = str(query)
            if "FROM class_sessions" in text:
                res.fetchone.return_value = dict(session_row)
            elif "FROM enrollments WHERE course_id" in text:
                res.fetchall.return_value = [{"student_id": "SV01"}]
            elif "FROM attendance_logs a" in text:
                res.fetchall.return_value = []
            elif "FROM vectors.face_embeddings" in text:
                res.fetchall.return_value = [{
                    "student_id": "SV01",
                    "full_name": "Le Van B",
                    "embedding_id": 3,
                    "embedding": Vector(student_vec.tolist()),
                }]
            elif "FROM enrollments WHERE student_id" in text:
                res.fetchone.return_value = {"exists": 1}
            elif "INSERT INTO attendance_logs" in text:
                res.fetchone.return_value = dict(inserted_log)
            return res

        conn = connection.return_value.__enter__.return_value
        conn.execute.side_effect = execute_sql

        base_bgr = np.array([120, 132, 160], dtype=np.uint8)
        _, jpeg = _make_jpeg_frame(tuple(int(x) for x in base_bgr))

        with patch("src.events.register_vector"), patch("builtins.print"), \
                self.client.websocket_connect("/ws/events") as events_ws, \
                self.client.websocket_connect("/ws/sessions/7/attendance") as ws:
            self.assertEqual(events_ws.receive_json()["type"], "connected")
            ready = ws.receive_json()
            self.assertEqual(ready["type"], "ready")
            self.assertEqual(ready["status"], "OPEN")

            # Step 1: Send 1st keyframe -> immediate student match (<0.3s) & VERIFYING_LIVENESS
            ws.send_bytes(pack_keyframe_packet(0.0, jpeg))
            state_msg = ws.receive_json()
            self.assertEqual(state_msg["type"], "frame_state")
            self.assertEqual(state_msg["state"], "VERIFYING_LIVENESS")
            self.assertEqual(state_msg["match"]["student_id"], "SV01")

            # Step 2: Stream 150 frames (5.0s @ 30 FPS) of 84 BPM (1.4 Hz) modulated ROI frames
            final_msg = None
            for idx in range(1, 151):
                t = idx / 30.0
                wave = np.sin(2 * np.pi * 1.4 * t)
                # Subtle realistic RGB pulse around base_bgr=(120,132,160) -> RGB=(160,132,120)
                r = int(round(160 + 1.5 * wave))
                g = int(round(132 + 3.0 * wave))
                b = int(round(120 + 1.0 * wave))
                roi_frame = np.full((480, 640, 3), (b, g, r), dtype=np.uint8)
                ws.send_bytes(pack_roi_packet(t, roi_frame, primary_box, seq=idx))
                if idx in (5, 10, 15) or idx % 5 == 0:
                    # Drain intermediate progress or final attendance result when emitted
                    pass
                # Refresh keyframe timestamp every 15 frames so anti-tamper window stays fresh
                if idx % 15 == 0 and idx < 150:
                    ws.send_bytes(pack_keyframe_packet(t, jpeg))

            # Collect messages until attendance_result arrives
            for _ in range(45):
                msg = ws.receive_json()
                if msg["type"] == "attendance_result":
                    final_msg = msg
                    break

            self.assertIsNotNone(final_msg)
            self.assertEqual(final_msg["status"], "PRESENT")
            self.assertEqual(final_msg["match"]["student_id"], "SV01")
            self.assertGreater(final_msg["liveness"]["bpm"], 75.0)
            self.assertEqual(final_msg["liveness"]["bpm_count"], 3)

            # Event hub pushed attendance_recorded globally
            pushed = events_ws.receive_json()
            self.assertEqual(pushed["type"], "attendance_recorded")
            self.assertEqual(pushed["student_id"], "SV01")

            # Next keyframe immediately recognizes student as PRESENT without re-running pulse gate
            ws.send_bytes(pack_keyframe_packet(5.5, jpeg))
            after = ws.receive_json()
            self.assertEqual(after["state"], "PRESENT")

    @patch("src.realtime_api.get_pipeline")
    @patch("src.realtime_api.get_conn")
    def test_realtime_attendance_rejects_flat_spoof_and_records_throttled_alert(
        self, connection, get_pipe
    ):
        student_vec = normalize(np.ones(512, dtype=np.float32))
        pipeline = MagicMock()
        get_pipe.return_value = pipeline
        primary_box = np.array([210.0, 120.0, 430.0, 380.0])
        pipeline.detect.return_value = [(primary_box, np.full((5, 2), 260.0))]
        pipeline.embed.return_value = student_vec

        alerts_inserted = []

        def execute_sql(query, params=None):
            res = MagicMock()
            text = str(query)
            if "FROM class_sessions" in text:
                res.fetchone.return_value = {"session_id": 9, "course_id": "CS101", "status": "OPEN"}
            elif "FROM enrollments WHERE course_id" in text:
                res.fetchall.return_value = [{"student_id": "SV02"}]
            elif "FROM attendance_logs a" in text:
                res.fetchall.return_value = []
            elif "FROM vectors.face_embeddings" in text:
                res.fetchall.return_value = [{
                    "student_id": "SV02",
                    "full_name": "Pham Van C",
                    "embedding_id": 4,
                    "embedding": student_vec,
                }]
            elif "INSERT INTO spoofing_alerts" in text:
                alerts_inserted.append(params)
            elif "INSERT INTO attendance_logs" in text:
                raise AssertionError("Flat spoof must never insert attendance")
            return res

        conn = connection.return_value.__enter__.return_value
        conn.execute.side_effect = execute_sql
        flat_frame, jpeg = _make_jpeg_frame((100, 120, 150))

        with patch("src.events.register_vector"), patch("builtins.print"), \
                self.client.websocket_connect("/ws/sessions/9/attendance") as ws:
            self.assertEqual(ws.receive_json()["type"], "ready")
            ws.send_bytes(pack_keyframe_packet(0.0, jpeg))
            self.assertEqual(ws.receive_json()["state"], "VERIFYING_LIVENESS")

            for idx in range(1, 151):
                t = idx / 30.0
                ws.send_bytes(pack_roi_packet(t, flat_frame, primary_box, seq=idx))
                if idx % 15 == 0 and idx < 150:
                    ws.send_bytes(pack_keyframe_packet(t, jpeg))

            fake_msg = None
            for _ in range(45):
                msg = ws.receive_json()
                if msg["type"] == "attendance_result":
                    fake_msg = msg
                    break

            self.assertIsNotNone(fake_msg)
            self.assertEqual(fake_msg["status"], "FAKE")
            self.assertEqual(len(alerts_inserted), 1)
            self.assertEqual(alerts_inserted[0][1], "SV02")


@unittest.skipUnless(YOLO_FACE_ONNX.is_file() and ARCFACE_ONNX.is_file(), "Requires local ONNX face models")
class RealOnnxBiometricStreamTests(unittest.TestCase):
    def test_real_onnx_registration_and_30hz_pos_attendance(self):
        from pathlib import Path
        import insightface

        sample_path = Path(insightface.__file__).parent / "data/images/t1.jpg"
        if not sample_path.is_file():
            self.skipTest("InsightFace sample image not present")

        pipeline = get_pipeline()
        raw = cv2.imread(str(sample_path))
        faces = pipeline.detect(raw)
        self.assertGreaterEqual(len(faces), 1)
        box = max(faces, key=lambda f: float(np.prod(f[0][2:] - f[0][:2])))[0].astype(int)
        x1, y1, x2, y2 = box
        w, h = x2 - x1, y2 - y1
        crop = raw[max(0, y1 - h // 3):min(raw.shape[0], y2 + h // 3),
                   max(0, x1 - w // 3):min(raw.shape[1], x2 + w // 3)]
        scale = min(380 / crop.shape[1], 380 / crop.shape[0])
        crop = cv2.resize(crop, None, fx=scale, fy=scale)
        canvas = np.full((480, 640, 3), 110, dtype=np.uint8)
        ch, cw = crop.shape[:2]
        canvas[(480 - ch) // 2:(480 - ch) // 2 + ch, (640 - cw) // 2:(640 - cw) // 2 + cw] = crop

        reg = RealtimeRegistrationSession(target_samples=5)
        for step in range(4):
            out = reg.process_frame(pipeline, canvas, step * 0.2)
            self.assertEqual(out["state"], "CAPTURING")
        done = reg.process_frame(pipeline, canvas, 1.0)
        self.assertEqual(done["state"], "READY_TO_SAVE")
        enrolled_vec = done["embedding"]
        self.assertAlmostEqual(float(np.linalg.norm(enrolled_vec)), 1.0, places=5)

        tracker = RealtimeAttendanceTracker()
        kf = tracker.process_keyframe(
            pipeline,
            canvas,
            0.0,
            match_fn=lambda v: {"student_id": "SV_ONNX", "full_name": "ONNX User", "similarity": float(np.clip(np.dot(v, enrolled_vec), -1, 1))},
            is_enrolled_fn=lambda _: True,
            get_existing_attendance_fn=lambda _: None,
        )
        self.assertEqual(kf["state"], "VERIFYING_LIVENESS")
        self.assertGreater(kf["match"]["similarity"], 0.99)

        base = canvas.astype(np.float32)
        final = None
        with patch("builtins.print"):
            for idx in range(1, 151):
                t = idx / 30.0
                wave = np.sin(2 * np.pi * 1.3 * t)
                mod = np.clip(
                    base * np.array([1 + 0.004 * wave, 1 + 0.012 * wave, 1 + 0.003 * wave], dtype=np.float32),
                    1,
                    254,
                ).astype(np.uint8)
                pkt = parse_ws_packet(pack_roi_packet(t, mod, kf["bbox"], seq=idx))
                out = tracker.process_roi_sample(pkt["rgb"], t)
                if idx % 15 == 0:
                    tracker.last_keyframe_time = t
                if out and out["type"] == "liveness_final":
                    final = out
                    break

        self.assertIsNotNone(final)
        self.assertEqual(final["liveness"]["status"], "REAL")
        self.assertGreater(final["liveness"]["bpm"], 75.0)


if __name__ == "__main__":
    unittest.main()
