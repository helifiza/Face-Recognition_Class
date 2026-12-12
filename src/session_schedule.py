"""Realtime session schedule enforcement, LATE classification, and automatic closure."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import EARLY_OPEN_MINUTES, LATE_AFTER_MINUTES, SESSION_TIMEZONE
from .events import event_hub, runtime_cache


def get_app_timezone(name: str = SESSION_TIMEZONE):
    try:
        return ZoneInfo(name)
    except Exception:
        if name in ("Asia/Ho_Chi_Minh", "Asia/Saigon", "UTC+7"):
            return timezone(timedelta(hours=7), name="Asia/Ho_Chi_Minh")
        raise


APP_TZ = get_app_timezone()


def now_local() -> datetime:
    """Current wall-clock datetime in configured classroom timezone (Asia/Ho_Chi_Minh)."""
    return datetime.now(APP_TZ)


def _as_date(value) -> date:
    return value if isinstance(value, date) and not isinstance(value, datetime) else date.fromisoformat(str(value))


def _as_time(value) -> time:
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    return time.fromisoformat(str(value))


def evaluate_session_schedule(session: dict, now: datetime | None = None) -> dict:
    """Check whether a session can be opened/attended at `now` and classify PRESENT vs LATE."""
    if (not isinstance(session, dict)
            or session.get("session_date") is None
            or session.get("start_time") is None
            or session.get("end_time") is None):
        return {
            "has_schedule": False,
            "expired": False,
            "can_open": True,
            "can_attend": True,
            "attendance_status": "PRESENT",
            "reason": None,
        }

    current = (now.astimezone(APP_TZ) if now.tzinfo else now.replace(tzinfo=APP_TZ)) if now else now_local()
    s_date = _as_date(session["session_date"])
    s_start = _as_time(session["start_time"])
    s_end = _as_time(session["end_time"])

    start_dt = datetime.combine(s_date, s_start, tzinfo=APP_TZ)
    end_dt = datetime.combine(s_date, s_end, tzinfo=APP_TZ)
    open_from_dt = start_dt - timedelta(minutes=EARLY_OPEN_MINUTES)
    late_after_dt = start_dt + timedelta(minutes=LATE_AFTER_MINUTES)

    if current >= end_dt:
        return {
            "has_schedule": True,
            "expired": True,
            "can_open": False,
            "can_attend": False,
            "attendance_status": None,
            "reason": "Session has already ended",
            "open_from": open_from_dt,
            "late_after": late_after_dt,
            "end_at": end_dt,
        }

    if current.date() != s_date:
        return {
            "has_schedule": True,
            "expired": False,
            "can_open": False,
            "can_attend": False,
            "attendance_status": None,
            "reason": "Session can only be opened on its scheduled date",
            "open_from": open_from_dt,
            "late_after": late_after_dt,
            "end_at": end_dt,
        }

    if current < open_from_dt:
        return {
            "has_schedule": True,
            "expired": False,
            "can_open": False,
            "can_attend": False,
            "attendance_status": None,
            "reason": f"Session can only be opened within {EARLY_OPEN_MINUTES} minutes before start time",
            "open_from": open_from_dt,
            "late_after": late_after_dt,
            "end_at": end_dt,
        }

    attendance_status = "LATE" if current > late_after_dt else "PRESENT"
    return {
        "has_schedule": True,
        "expired": False,
        "can_open": True,
        "can_attend": True,
        "attendance_status": attendance_status,
        "reason": None,
        "open_from": open_from_dt,
        "late_after": late_after_dt,
        "end_at": end_dt,
    }


def close_expired_sessions(conn_factory, now: datetime | None = None) -> list[int]:
    """Atomically transition any session past session_date + end_time to CLOSED."""
    current = (now.astimezone(APP_TZ) if now.tzinfo else now.replace(tzinfo=APP_TZ)) if now else now_local()
    today = current.date()
    now_time = current.timetz().replace(tzinfo=None)
    with conn_factory() as conn:
        rows = conn.execute(
            """UPDATE class_sessions
               SET status = 'CLOSED'
               WHERE status <> 'CLOSED'
                 AND (session_date < %s OR (session_date = %s AND end_time <= %s))
               RETURNING session_id""",
            (today, today, now_time),
        ).fetchall()
    closed_ids = [int(row["session_id"]) for row in rows if isinstance(row, dict) and "session_id" in row]
    for sid in closed_ids:
        runtime_cache.invalidate_session(sid)
        event_hub.publish("session_status_changed", {
            "session_id": sid,
            "status": "CLOSED",
            "auto_closed": True,
        })
    return closed_ids
