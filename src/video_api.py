"""Video enrollment without liveness; attendance checks liveness after matching."""
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from uuid import uuid4
from fastapi import APIRouter, File, HTTPException, UploadFile
from .config import SIM_THRESHOLD
from .database import get_conn
from .events import event_hub, runtime_cache
from .session_schedule import close_expired_sessions, evaluate_session_schedule
from .vector_database import add_embedding, search
from .core.face_pipeline import get_pipeline

router = APIRouter()
# Reuse Uvicorn's configured handler so INFO events appear in Docker logs.
logger = logging.getLogger("uvicorn.error")


def analyze(upload, *, recognition_first=False):
    path = None
    try:
        suffix = Path(upload.filename or "video.mp4").suffix.lower()
        if suffix not in {".mp4", ".webm", ".mov"}:
            suffix = ".mp4"
        with NamedTemporaryFile(suffix=suffix, delete=False) as temporary:
            path = Path(temporary.name)
            total = 0
            while chunk := upload.file.read(1024*1024):
                total += len(chunk)
                if total > 20*1024*1024:
                    raise HTTPException(413, "Video exceeds 20 MB")
                temporary.write(chunk)
        pipeline = get_pipeline()
        if recognition_first:
            return pipeline.prepare_recognition(path)
        return pipeline.process_video(path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
        upload.file.close()


@router.post("/students/{student_id}/face", status_code=201)
def register_face(student_id: str, video: UploadFile = File(...)):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM students WHERE student_id=%s AND status='ACTIVE'",
                            (student_id,)).fetchone():
            raise HTTPException(404, "Active student not found")
    quality, vector = analyze(video)
    # Enrollment stores no pulse measurements; only attendance evaluates rPPG.
    saved = add_embedding(student_id, vector)
    runtime_cache.invalidate_vectors()
    event_hub.publish("face_registered", {
        "student_id": student_id,
        "embedding_id": saved.get("embedding_id") if isinstance(saved, dict) else None,
        "source": "video-upload",
    })
    return {**saved, "liveness": quality}


@router.post("/sessions/{session_id}/recognize")
def recognize(session_id: int, video: UploadFile = File(...)):
    context = f"[ATTENDANCE] request_id={uuid4().hex[:12]} | session_id={session_id}"
    started = perf_counter()
    logger.info("%s | event=START", context)
    try:
        result = _recognize(session_id, video, context)
    except HTTPException as exc:
        logger.warning(
            "%s | event=REJECTED | http_status=%s | reason=%r | elapsed_s=%.3f",
            context, exc.status_code, exc.detail, perf_counter() - started,
        )
        raise
    except Exception:
        logger.exception("%s | event=ERROR | elapsed_s=%.3f", context, perf_counter() - started)
        raise
    # _recognize has exited its database contexts, including the commit.
    if result.get("status") in ("PRESENT", "LATE"):
        runtime_cache.invalidate_session(session_id)
        att = result.get("attendance")
        match_info = result.get("match") or {}
        enriched_att = {**att, "full_name": match_info.get("full_name")} if isinstance(att, dict) else att
        event_hub.publish("attendance_recorded", {
            "session_id": session_id,
            "student_id": match_info.get("student_id"),
            "status": result["status"],
            "attendance": enriched_att,
            "match": result.get("match"),
            "liveness": result.get("liveness"),
        })
    elif result.get("status") == "FAKE":
        event_hub.publish("spoofing_alert", {
            "session_id": session_id,
            "student_id": result.get("match", {}).get("student_id"),
            "liveness": result.get("liveness"),
        })
    logger.info("%s | event=RESULT | status=%s | elapsed_s=%.3f",
                context, result["status"], perf_counter() - started)
    return result


def _recognize(session_id, video, log_context):
    with get_conn() as conn:
        session = conn.execute("SELECT * FROM class_sessions WHERE session_id=%s", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "Session not found")
        if session["status"] != "OPEN":
            raise HTTPException(409, "Session must be OPEN")
        initial_sched = evaluate_session_schedule(session)
    if not initial_sched["can_attend"]:
        if initial_sched["expired"]:
            close_expired_sessions(get_conn)
        raise HTTPException(409, initial_sched["reason"])
    logger.info("%s | event=ANALYZE_VIDEO", log_context)
    pulse, vector = analyze(video, recognition_first=True)
    expired_during_analysis = False
    reject_reason = None
    with get_conn() as conn:
        # Lock the session until commit so it cannot close during attendance insertion.
        session = conn.execute("SELECT * FROM class_sessions WHERE session_id=%s FOR UPDATE",
                               (session_id,)).fetchone()
        if not session or session["status"] != "OPEN":
            raise HTTPException(409, "Session is no longer OPEN")
        live_sched = evaluate_session_schedule(session)
        if not live_sched["can_attend"]:
            if live_sched["expired"]:
                conn.execute("UPDATE class_sessions SET status='CLOSED' WHERE session_id=%s", (session_id,))
                expired_during_analysis = True
            reject_reason = live_sched["reason"]
        else:
            matches = search(conn, vector, 1)
            logger.info("%s | event=MATCH | student_id=%r | similarity=%s | threshold=%.4f",
                        log_context, matches[0]["student_id"] if matches else None,
                        f"{matches[0]['similarity']:.4f}" if matches else "N/A", SIM_THRESHOLD)
            if not matches or matches[0]["similarity"] < SIM_THRESHOLD:
                logger.info("%s | event=SKIP_LIVENESS | reason=%s", log_context,
                            "NO_MATCH" if not matches else "SIMILARITY_BELOW_THRESHOLD")
                return {"status": "UNKNOWN",
                        "liveness": {"status": "NOT_CHECKED", "bpm": None, "snr_db": None}}
            match = matches[0]
            if not conn.execute("SELECT 1 FROM enrollments WHERE student_id=%s AND course_id=%s",
                                (match["student_id"], session["course_id"])).fetchone():
                raise HTTPException(409, "Student is not enrolled in this course")
            logger.info("%s | event=CHECK_LIVENESS", log_context)
            try:
                quality = pulse.check_liveness()
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(503, str(exc)) from exc
            snr, bpm = quality.get("snr_db"), quality.get("bpm")
            logger.info("%s | event=LIVENESS | status=%s | SNR=%s dB | BPM_mean=%s | BPM_count=%s",
                        log_context, quality["status"],
                        f"{snr:.2f}" if snr is not None else "N/A",
                        f"{bpm:.2f}" if bpm is not None else "N/A", quality.get("bpm_count"))
            if quality["status"] != "REAL":
                logger.info("%s | event=SKIP_ATTENDANCE | reason=LIVENESS_NOT_REAL", log_context)
                if quality["status"] == "FAKE":
                    alert_type = "BPM_AT_OR_BELOW_THRESHOLD" if bpm is not None else quality["reason"]
                    conn.execute("""INSERT INTO spoofing_alerts (session_id,student_id,spoof_type,spoof_score)
                        VALUES (%s,%s,%s,%s)""",
                        (session_id, match["student_id"], alert_type, snr))
                return {"status": quality["status"], "match": match, "liveness": quality}
            att_status = live_sched["attendance_status"]
            row = conn.execute("""INSERT INTO attendance_logs (session_id,student_id,status,similarity)
                VALUES (%s,%s,%s,%s) ON CONFLICT (session_id,student_id) DO NOTHING RETURNING *""",
                (session_id, match["student_id"], att_status, match["similarity"])).fetchone()
            created = row is not None
            if not created:
                row = conn.execute("SELECT * FROM attendance_logs WHERE session_id=%s AND student_id=%s",
                                   (session_id, match["student_id"])).fetchone()
            final_status = (row.get("status") if created and isinstance(row, dict) and row.get("status") else att_status) if created else "ALREADY_PRESENT"
            return {"status": final_status, "attendance": row,
                    "match": match, "liveness": quality}
    if expired_during_analysis:
        runtime_cache.invalidate_session(session_id)
        event_hub.publish("session_status_changed", {"session_id": session_id, "status": "CLOSED", "auto_closed": True})
    raise HTTPException(409, reject_reason)
