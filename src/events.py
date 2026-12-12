"""Thread-safe realtime event hub and in-memory vector/session caches."""
import asyncio
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from fastapi.encoders import jsonable_encoder
import numpy as np
from pgvector.psycopg import register_vector
from .config import INSIGHTFACE_MODEL, SIM_THRESHOLD
from .vector_database import normalize


def _enqueue_nonblocking(queue: asyncio.Queue, message: dict):
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(message)
    except asyncio.QueueFull:
        pass


class RealtimeEventHub:
    """Broadcast domain mutations from sync worker threads and async WebSockets alike."""

    def __init__(self):
        self._lock = Lock()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def subscribe(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=128)
        entry = (loop, queue)
        with self._lock:
            self._subscribers.add(entry)
        return entry

    def unsubscribe(self, entry: tuple[asyncio.AbstractEventLoop, asyncio.Queue]):
        with self._lock:
            self._subscribers.discard(entry)

    def publish(self, event_type: str, payload: dict | None = None):
        message = jsonable_encoder({
            "type": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **(payload or {}),
        })
        with self._lock:
            subscribers = list(self._subscribers)
        for loop, queue in subscribers:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_enqueue_nonblocking, queue, message)
                except RuntimeError:
                    pass


class RealtimeRuntimeCache:
    """RAM cache for active student embeddings and open session rosters/attendance."""

    def __init__(self, ttl_seconds: float = 30.0):
        self._lock = Lock()
        self._ttl = ttl_seconds
        self._vectors_loaded_at = 0.0
        self._matrix: np.ndarray | None = None
        self._meta: list[dict] = []
        self._sessions: dict[int, dict] = {}

    def invalidate_vectors(self):
        with self._lock:
            self._vectors_loaded_at = 0.0
            self._matrix = None
            self._meta = []

    def invalidate_session(self, session_id: int | None = None):
        with self._lock:
            if session_id is None:
                self._sessions.clear()
            else:
                self._sessions.pop(int(session_id), None)

    def invalidate_all(self):
        self.invalidate_vectors()
        self.invalidate_session(None)

    def _ensure_vectors(self, conn_factory):
        now = monotonic()
        with self._lock:
            if self._matrix is not None and (now - self._vectors_loaded_at) < self._ttl:
                return self._matrix, self._meta
        with conn_factory() as conn:
            register_vector(conn)
            rows = conn.execute(
                """SELECT s.student_id, s.full_name, v.embedding_id, v.embedding
                   FROM vectors.face_embeddings v
                   JOIN entities.students s USING (student_id)
                   WHERE s.status='ACTIVE' AND v.model_name=%s
                   ORDER BY v.embedding_id""",
                (INSIGHTFACE_MODEL,),
            ).fetchall()
        meta = []
        vectors = []
        for row in rows:
            try:
                vec = normalize(row["embedding"])
            except ValueError:
                continue
            vectors.append(vec)
            meta.append({
                "student_id": row["student_id"],
                "full_name": row["full_name"],
                "embedding_id": row["embedding_id"],
            })
        matrix = np.stack(vectors, axis=0) if vectors else np.empty((0, 512), dtype=np.float32)
        with self._lock:
            self._matrix = matrix
            self._meta = meta
            self._vectors_loaded_at = monotonic()
        return matrix, meta

    def match_vector(self, conn_factory, vector, threshold: float = SIM_THRESHOLD) -> dict | None:
        query = normalize(vector)
        matrix, meta = self._ensure_vectors(conn_factory)
        if len(matrix) == 0:
            return None
        scores = matrix @ query
        best_index = int(np.argmax(scores))
        similarity = float(np.clip(scores[best_index], -1.0, 1.0))
        if similarity < threshold:
            return None
        return {**meta[best_index], "similarity": similarity}

    def get_session_state(self, conn_factory, session_id: int) -> dict | None:
        now = monotonic()
        sid = int(session_id)
        with self._lock:
            cached = self._sessions.get(sid)
            if cached is not None and (now - cached["loaded_at"]) < self._ttl:
                return {
                    "session": dict(cached["session"]),
                    "enrolled": set(cached["enrolled"]),
                    "attendance": dict(cached["attendance"]),
                }
        with conn_factory() as conn:
            session = conn.execute(
                "SELECT * FROM class_sessions WHERE session_id=%s",
                (sid,),
            ).fetchone()
            if not session:
                return None
            enrolled_rows = conn.execute(
                "SELECT student_id FROM enrollments WHERE course_id=%s",
                (session["course_id"],),
            ).fetchall()
            att_rows = conn.execute(
                """SELECT a.*, s.full_name FROM attendance_logs a
                   JOIN students s USING (student_id) WHERE session_id=%s""",
                (sid,),
            ).fetchall()
        entry = {
            "loaded_at": monotonic(),
            "session": dict(session),
            "enrolled": {row["student_id"] for row in enrolled_rows},
            "attendance": {row["student_id"]: dict(row) for row in att_rows},
        }
        with self._lock:
            self._sessions[sid] = entry
        return {
            "session": dict(entry["session"]),
            "enrolled": set(entry["enrolled"]),
            "attendance": dict(entry["attendance"]),
        }

    def record_attendance_in_cache(self, session_id: int, row: dict):
        sid = int(session_id)
        with self._lock:
            cached = self._sessions.get(sid)
            if cached is not None:
                cached["attendance"][row["student_id"]] = dict(row)


event_hub = RealtimeEventHub()
runtime_cache = RealtimeRuntimeCache()
