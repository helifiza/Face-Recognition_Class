"""FastAPI WebSocket endpoints for global realtime sync, face registration, and live attendance."""
import asyncio
import json
import logging
from time import monotonic
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from .config import SIM_THRESHOLD
from .core.face_pipeline import get_pipeline
from .core.realtime_tracker import (
    RealtimeAttendanceTracker,
    RealtimeRegistrationSession,
    decode_jpeg_frame,
    parse_ws_packet,
)
from .database import get_conn
from .events import event_hub, runtime_cache
from .session_schedule import close_expired_sessions, evaluate_session_schedule
from .vector_database import add_embedding

router = APIRouter()
logger = logging.getLogger("uvicorn.error")


def _load_active_student(student_id: str) -> dict | None:
    with get_conn() as conn:
        return conn.execute(
            "SELECT student_id, full_name, class_name, status FROM students WHERE student_id=%s AND status='ACTIVE'",
            (student_id,),
        ).fetchone()


def _save_realtime_embedding(student_id: str, vector) -> dict:
    with get_conn() as conn:
        student = conn.execute(
            "SELECT student_id, full_name FROM students WHERE student_id=%s AND status='ACTIVE'",
            (student_id,),
        ).fetchone()
        if not student:
            raise LookupError("Active student not found")
    saved = add_embedding(student_id, vector)
    runtime_cache.invalidate_vectors()
    event_hub.publish("face_registered", {
        "student_id": student_id,
        "embedding_id": saved["embedding_id"],
        "source": "ws-realtime",
    })
    return saved


def _commit_realtime_attendance(session_id: int, match: dict, liveness: dict) -> dict:
    student_id = match["student_id"]
    auto_closed = False
    reject_reason = None
    with get_conn() as conn:
        session = conn.execute(
            "SELECT * FROM class_sessions WHERE session_id=%s FOR UPDATE",
            (session_id,),
        ).fetchone()
        if not session or session["status"] != "OPEN":
            raise ConflictError("Session is no longer OPEN")
        schedule = evaluate_session_schedule(session)
        if not schedule["can_attend"]:
            if schedule["expired"]:
                conn.execute("UPDATE class_sessions SET status='CLOSED' WHERE session_id=%s", (session_id,))
                auto_closed = True
            reject_reason = schedule["reason"]
        else:
            enrolled = conn.execute(
                "SELECT 1 FROM enrollments WHERE student_id=%s AND course_id=%s",
                (student_id, session["course_id"]),
            ).fetchone()
            if not enrolled:
                raise ConflictError("Student is not enrolled in this course")
            att_status = schedule["attendance_status"]
            row = conn.execute(
                """INSERT INTO attendance_logs (session_id, student_id, status, similarity, camera_id)
                   VALUES (%s, %s, %s, %s, 'ws-realtime')
                   ON CONFLICT (session_id, student_id) DO NOTHING
                   RETURNING *""",
                (session_id, student_id, att_status, match["similarity"]),
            ).fetchone()
            created = row is not None
            if not created:
                row = conn.execute(
                    "SELECT * FROM attendance_logs WHERE session_id=%s AND student_id=%s",
                    (session_id, student_id),
                ).fetchone()
            enriched = {**row, "full_name": match["full_name"]}

    if auto_closed:
        runtime_cache.invalidate_session(session_id)
        event_hub.publish("session_status_changed", {"session_id": session_id, "status": "CLOSED", "auto_closed": True})
    if reject_reason is not None:
        raise ConflictError(reject_reason)

    runtime_cache.record_attendance_in_cache(session_id, enriched)
    status = (enriched.get("status") or att_status) if created else "ALREADY_PRESENT"
    if created:
        logger.info(
            "[REALTIME-ATTENDANCE] session_id=%s | student_id=%r | status=%s | similarity=%.4f | bpm=%.2f",
            session_id, student_id, status, match["similarity"], liveness.get("bpm") or 0.0,
        )
        event_hub.publish("attendance_recorded", {
            "session_id": session_id,
            "student_id": student_id,
            "status": status,
            "attendance": enriched,
            "match": match,
            "liveness": liveness,
        })
    return {
        "type": "attendance_result",
        "status": status,
        "attendance": enriched,
        "match": match,
        "liveness": liveness,
    }


def _record_realtime_spoof_alert(session_id: int, match: dict, liveness: dict, throttle: dict[str, float]):
    student_id = match["student_id"]
    now = monotonic()
    if now - throttle.get(student_id, -999.0) < 10.0:
        return False
    throttle[student_id] = now
    bpm = liveness.get("bpm")
    snr = liveness.get("snr_db")
    alert_type = liveness.get("reason") or ("BPM_AT_OR_BELOW_THRESHOLD" if bpm is not None else "NO_MEASURABLE_PULSE")
    with get_conn() as conn:
        session = conn.execute(
            "SELECT status FROM class_sessions WHERE session_id=%s",
            (session_id,),
        ).fetchone()
        if not session or session["status"] != "OPEN":
            return False
        conn.execute(
            """INSERT INTO spoofing_alerts (session_id, student_id, spoof_type, spoof_score)
               VALUES (%s, %s, %s, %s)""",
            (session_id, student_id, alert_type, snr),
        )
    event_hub.publish("spoofing_alert", {
        "session_id": session_id,
        "student_id": student_id,
        "spoof_type": alert_type,
        "liveness": liveness,
    })
    return True


class ConflictError(Exception):
    pass


@router.websocket("/ws/events")
async def ws_events(websocket: WebSocket):
    await websocket.accept()
    subscription = event_hub.subscribe()
    _, queue = subscription

    async def sender():
        while True:
            event = await queue.get()
            await websocket.send_json(event)

    send_task = asyncio.create_task(sender())
    try:
        await websocket.send_json({"type": "connected", "mode": "realtime"})
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.debug("Event WebSocket closed", exc_info=True)
    finally:
        event_hub.unsubscribe(subscription)
        send_task.cancel()
        try:
            await send_task
        except (asyncio.CancelledError, Exception):
            pass


@router.websocket("/ws/students/{student_id}/register")
async def ws_register_face(websocket: WebSocket, student_id: str):
    await websocket.accept()
    try:
        student = await asyncio.to_thread(_load_active_student, student_id)
        if not student:
            await websocket.send_json({"type": "error", "status": 404, "detail": "Active student not found"})
            await websocket.close(code=1008)
            return
        try:
            pipeline = await asyncio.to_thread(get_pipeline)
        except RuntimeError as exc:
            await websocket.send_json({"type": "error", "status": 503, "detail": str(exc)})
            await websocket.close(code=1011)
            return

        session = RealtimeRegistrationSession()
        await websocket.send_json({
            "type": "ready",
            "student_id": student["student_id"],
            "full_name": student["full_name"],
            "target": session.target_samples,
        })

        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("text"):
                try:
                    cmd = json.loads(message["text"])
                except ValueError:
                    await websocket.send_json({"type": "error", "status": 422, "detail": "Invalid JSON message"})
                    continue
                if not isinstance(cmd, dict):
                    continue
                if cmd.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                elif cmd.get("type") in ("arm", "reset"):
                    session.arm()
                    await websocket.send_json({
                        "type": "armed",
                        "student_id": student_id,
                        "target": session.target_samples,
                    })
                continue

            payload = message.get("bytes")
            if not payload:
                continue
            try:
                packet = parse_ws_packet(payload)
                if packet["type"] != "keyframe":
                    await websocket.send_json({"type": "error", "status": 422, "detail": "Registration expects keyframe packets"})
                    continue
                out = await asyncio.to_thread(
                    lambda: session.process_frame(
                        pipeline,
                        decode_jpeg_frame(packet["image_bytes"]),
                        packet["timestamp"],
                    )
                )
            except ValueError as exc:
                await websocket.send_json({"type": "error", "status": 422, "detail": str(exc)})
                continue

            if out.get("state") == "READY_TO_SAVE":
                try:
                    saved = await asyncio.to_thread(_save_realtime_embedding, student_id, out["embedding"])
                except LookupError as exc:
                    await websocket.send_json({"type": "error", "status": 404, "detail": str(exc)})
                    await websocket.close(code=1008)
                    return
                await websocket.send_json(jsonable_encoder({
                    "type": "registered",
                    "student_id": student_id,
                    "embedding_id": saved["embedding_id"],
                    "created_at": saved["created_at"],
                    "samples_used": out["samples_used"],
                    "bbox": out["bbox"],
                    "landmarks": out["landmarks"],
                    "liveness": {"status": "NOT_CHECKED", "bpm": None, "snr_db": None},
                }))
            else:
                await websocket.send_json(jsonable_encoder(out))
    except WebSocketDisconnect:
        pass


@router.websocket("/ws/sessions/{session_id}/attendance")
async def ws_session_attendance(websocket: WebSocket, session_id: int):
    await websocket.accept()
    try:
        initial = await asyncio.to_thread(runtime_cache.get_session_state, get_conn, session_id)
        if not initial:
            await websocket.send_json({"type": "error", "status": 404, "detail": "Session not found"})
            await websocket.close(code=1008)
            return
        try:
            pipeline = await asyncio.to_thread(get_pipeline)
        except RuntimeError as exc:
            await websocket.send_json({"type": "error", "status": 503, "detail": str(exc)})
            await websocket.close(code=1011)
            return

        tracker = RealtimeAttendanceTracker()
        spoof_throttle: dict[str, float] = {}
        await websocket.send_json(jsonable_encoder({
            "type": "ready",
            "session_id": session_id,
            "status": initial["session"]["status"],
            "course_id": initial["session"]["course_id"],
        }))

        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("text"):
                try:
                    cmd = json.loads(message["text"])
                except ValueError:
                    await websocket.send_json({"type": "error", "status": 422, "detail": "Invalid JSON message"})
                    continue
                if not isinstance(cmd, dict):
                    continue
                if cmd.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                elif cmd.get("type") == "reset":
                    tracker.reset_track()
                    await websocket.send_json({"type": "reset_ok"})
                continue

            payload = message.get("bytes")
            if not payload:
                continue
            try:
                packet = parse_ws_packet(payload)
            except ValueError as exc:
                await websocket.send_json({"type": "error", "status": 422, "detail": str(exc)})
                continue

            state = await asyncio.to_thread(runtime_cache.get_session_state, get_conn, session_id)
            if not state:
                await websocket.send_json({"type": "error", "status": 404, "detail": "Session not found"})
                await websocket.close(code=1008)
                return
            session_status = state["session"]["status"]
            schedule = evaluate_session_schedule(state["session"])
            if session_status != "OPEN" or not schedule["can_attend"]:
                if schedule["expired"] and session_status != "CLOSED":
                    await asyncio.to_thread(close_expired_sessions, get_conn)
                    session_status = "CLOSED"
                tracker.reset_track()
                if packet["type"] == "keyframe":
                    msg = (
                        "Buổi học đã hết giờ theo lịch và tự động đóng điểm danh."
                        if schedule["expired"]
                        else "Chưa tới khung giờ điểm danh hoặc không đúng ngày học đã lên lịch."
                        if session_status == "OPEN"
                        else "Hãy mở buổi học trước khi điểm danh."
                    )
                    await websocket.send_json({
                        "type": "frame_state",
                        "state": "SESSION_CLOSED",
                        "session_status": session_status,
                        "message": msg,
                    })
                continue

            if packet["type"] == "keyframe":
                try:
                    frame_result = await asyncio.to_thread(
                        lambda: tracker.process_keyframe(
                            pipeline,
                            decode_jpeg_frame(packet["image_bytes"]),
                            packet["timestamp"],
                            match_fn=lambda vec: runtime_cache.match_vector(get_conn, vec, SIM_THRESHOLD),
                            is_enrolled_fn=lambda sid: sid in state["enrolled"],
                            get_existing_attendance_fn=lambda sid: state["attendance"].get(sid),
                        )
                    )
                except ValueError as exc:
                    await websocket.send_json({"type": "error", "status": 422, "detail": str(exc)})
                    continue
                await websocket.send_json(jsonable_encoder(frame_result))
                continue

            if packet["type"] == "roi":
                roi_result = tracker.process_roi_sample(packet["rgb"], packet["timestamp"])
                if roi_result is None:
                    continue
                if roi_result["type"] == "pulse_progress":
                    await websocket.send_json(jsonable_encoder(roi_result))
                    continue
                if roi_result["type"] == "liveness_final":
                    decision = roi_result["liveness"]
                    match = roi_result["match"]
                    if decision["status"] == "REAL":
                        try:
                            committed = await asyncio.to_thread(
                                _commit_realtime_attendance, session_id, match, decision
                            )
                        except ConflictError as exc:
                            runtime_cache.invalidate_session(session_id)
                            tracker.reset_track()
                            await websocket.send_json({
                                "type": "error",
                                "status": 409,
                                "detail": str(exc),
                            })
                            continue
                        tracker.checked_in_student_id = match["student_id"]
                        tracker.state = committed["status"]
                        tracker.reset_pulse_only()
                        await websocket.send_json(jsonable_encoder(committed))
                    else:
                        await asyncio.to_thread(
                            _record_realtime_spoof_alert, session_id, match, decision, spoof_throttle
                        )
                        tracker.reset_pulse_only()
                        await websocket.send_json(jsonable_encoder({
                            "type": "attendance_result",
                            "status": "FAKE",
                            "match": match,
                            "liveness": decision,
                        }))
    except WebSocketDisconnect:
        pass
