"""파이 → 클라우드(rad2-cloud) 이벤트·사진·영상·학습용 행 올리기.

로컬 서버는 그대로 두고, 이벤트가 생기거나 바뀔 때 id 만 보낼 목록(outbox)에 넣는다.
따로 도는 스레드가 그 id 의 *지금* 내용을 읽어 올린다. 그래서
  - 판정·촬영 스레드가 네트워크를 기다리지 않는다 (Render 가 잠들어 있어도 카메라가 안 멈춤).
  - 인터넷이 끊기거나 파이를 껐다 켜도 data_dir/cloud_outbox.db 에 남아 있다가 나중에 올라간다.
  - final 이 여러 번 갱신돼도 마지막 내용 한 번만 올라간다 (클라우드는 (device_id, edge_event_id) 로 덮어씀).

보내는 것 (헤더 X-Device-Key: <기기 키>). 형식은 docs/CLOUD_API.md, docs/CLOUD_API_VIDEO_TRAINING.md
    event  POST {url}/api/device/events                                JSON (아래 payload)
           POST {url}/api/device/events/{edge_event_id}/photo          image/jpeg 원본
           POST {url}/api/device/events/{edge_event_id}/photo?thumb=1  image/jpeg 썸네일 (있으면)
    rows   POST {url}/api/device/events/{edge_event_id}/rows           application/gzip (final 의 학습용 행)
    video  POST {url}/api/device/events/{edge_event_id}/video?duration_s=&trigger_s=   video/mp4

일(job)은 (이벤트 id, 종류)마다 따로 재시도한다. 이벤트가 성공하면 rows·video 일을 넣는다(안 보낸 내용일 때만).
rows·video 는 클라우드에 아직 경로가 없을 수 있다(404 {"detail": "Not Found"} 또는 405).
그때는 이벤트 전송을 막지 않고 그 일만 6시간 뒤에 다시 해 본다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

log = logging.getLogger("cloud")

DETAIL_KEYS = ("end_situation", "behaviors", "reason", "path", "also", "track")
TOP_KEYS = ("kind", "person", "t", "started_at", "ended_at", "situation", "prob", "abnormal", "photo", "label")
JOBS = ("event", "rows", "video")
NO_ROUTE_RETRY_S = 6 * 3600      # 클라우드에 아직 rows·video 경로가 없을 때
MAX_ROWS_BYTES = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 20 * 1024 * 1024


class CloudHttpError(RuntimeError):
    def __init__(self, path: str, code: int, body: str):
        super().__init__(f"{path} → HTTP {code} {body[:200]}")
        self.code, self.body = code, body

    @property
    def no_route(self) -> bool:
        """클라우드에 이 경로가 아직 없음 (FastAPI 기본 404 는 {"detail": "Not Found"})"""
        return self.code == 405 or (self.code == 404 and '"detail"' in self.body and "not_found" not in self.body)

    @property
    def no_event(self) -> bool:
        """이벤트를 먼저 보내야 함 (클라우드 ApiError 404 not_found)"""
        return self.code == 404 and "not_found" in self.body

    @property
    def permanent(self) -> bool:
        """다시 보내도 안 되는 것 (너무 큼, 형식 틀림 등)"""
        return self.code in (400, 413, 415, 422)


def payload(device_id: str, ev: dict, person_key: str | None = None, model: str | None = None) -> dict:
    """파이 이벤트(store.get) → 클라우드 형식. camera 는 details 가 빈 객체."""
    out = {"device_id": device_id, "edge_event_id": ev["id"]}
    out.update({k: ev.get(k) for k in TOP_KEYS})
    out["person_key"] = person_key
    out["model"] = model
    out["details"] = {k: ev[k] for k in DETAIL_KEYS if k in ev} if ev.get("kind") == "final" else {}
    return out


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class CloudClient:
    def __init__(self, cfg: dict, data_dir: Path, get_event: Callable[[int], dict | None],
                 photo_file: Callable[[int], Path | None], thumb_of: Callable[[Path], Path],
                 extras: Callable[[int], dict] | None = None, model: str | None = None):
        self.url = str(cfg.get("url") or "").rstrip("/")
        self.key = str(cfg.get("device_key") or "")
        self.device_id = str(cfg.get("device_id") or "rad2pi")
        self.timeout = float(cfg.get("timeout_s", 30.0))     # Render 무료는 깨어나는 데 30초쯤 걸림
        self.enabled = bool(self.url)
        self._get, self._photo, self._thumb = get_event, photo_file, thumb_of
        self._extras = extras or (lambda _id: {})
        self.model = model
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._no_route_logged: set[str] = set()
        self.last_ok: float | None = None
        self.error: str | None = None
        self.db = sqlite3.connect(data_dir / "cloud_outbox.db", check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                event_id INTEGER NOT NULL,
                what TEXT NOT NULL,                 -- event | rows | video
                tries INTEGER NOT NULL DEFAULT 0,
                next_at REAL NOT NULL DEFAULT 0,
                ver INTEGER NOT NULL DEFAULT 0,     -- enqueue 할 때마다 +1
                PRIMARY KEY (event_id, what)
            );
            CREATE TABLE IF NOT EXISTS photos_sent (event_id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS rows_sent (event_id INTEGER PRIMARY KEY, sha TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS videos_sent (event_id INTEGER PRIMARY KEY, sha TEXT NOT NULL);
        """)
        # 예전 outbox(이벤트만) → jobs
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outbox'").fetchone():
            self.db.execute("INSERT OR IGNORE INTO jobs (event_id, what, tries, next_at, ver) "
                            "SELECT event_id, 'event', tries, next_at, ver FROM outbox")
            self.db.execute("DROP TABLE outbox")
        self.db.commit()

    # ---- 바깥에서 부르는 것
    def enqueue(self, event_id: int, what: str = "event") -> None:
        """이 이벤트를 (다시) 올려야 한다. 이미 목록에 있으면 바로 보내도록 당긴다."""
        if not self.enabled:
            return
        assert what in JOBS
        with self._lock:
            self.db.execute("INSERT INTO jobs (event_id, what) VALUES (?, ?) ON CONFLICT(event_id, what) "
                            "DO UPDATE SET next_at = 0, tries = 0, ver = ver + 1", (event_id, what))
            self.db.commit()
        self._wake.set()

    def pending(self) -> int:
        with self._lock:
            return int(self.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])

    def start(self) -> None:
        if not self.enabled:
            log.info("클라우드 꺼짐 (config.toml [cloud] url 이 비어 있음)")
            return
        log.info("클라우드: %s (device_id=%s, 기기 키 %s, 밀린 일 %d개)", self.url, self.device_id,
                 "있음" if self.key else "없음", self.pending())
        self._thread = threading.Thread(target=self._run, name="cloud", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    # ---- 스레드
    def _run(self) -> None:
        while not self._stop.is_set():
            if not self.run_once():
                self._wake.wait(60)
                self._wake.clear()

    def run_once(self) -> bool:
        """가장 이른 일 하나를 처리한다. 지금 할 일이 없으면 False (테스트에서도 부름)."""
        with self._lock:
            # 같은 시각이면 event 를 먼저 (rows·video 는 이벤트가 있어야 받음)
            row = self.db.execute("SELECT event_id, what, tries, next_at, ver FROM jobs "
                                  "ORDER BY next_at, what = 'event' DESC, event_id LIMIT 1").fetchone()
        if row is None:
            return False
        event_id, what, tries, next_at, ver = row
        if next_at > time.time():
            self._wake.wait(min(next_at - time.time(), 60))
            self._wake.clear()
            return True
        try:
            {"event": self._send_event, "rows": self._send_rows, "video": self._send_video}[what](event_id)
        except Exception as exc:  # noqa: BLE001
            self._failed(event_id, what, tries, ver, exc)
            return True
        self._done(event_id, what, ver)
        self.last_ok, self.error = time.time(), None
        return True

    def _done(self, event_id: int, what: str, ver: int) -> None:
        with self._lock:
            # 보내는 사이에 다시 enqueue 됐으면(ver 이 바뀜) 남겨 둬서 새 내용을 한 번 더 보낸다
            self.db.execute("DELETE FROM jobs WHERE event_id=? AND what=? AND ver=?", (event_id, what, ver))
            self.db.commit()

    def _failed(self, event_id: int, what: str, tries: int, ver: int, exc: Exception) -> None:
        tries += 1
        delay = min(5 * 2 ** min(tries - 1, 7), 600)   # 5초, 10초 … 최대 10분
        if isinstance(exc, CloudHttpError) and what != "event":
            if exc.no_route:
                if what not in self._no_route_logged:
                    self._no_route_logged.add(what)
                    log.info("클라우드에 아직 %s 받는 곳이 없음 → %d시간마다 다시 해 봄", what, NO_ROUTE_RETRY_S // 3600)
                delay = NO_ROUTE_RETRY_S
            elif exc.no_event:
                self.enqueue(event_id, "event")         # 이벤트부터 다시
            elif exc.permanent:
                log.warning("클라우드가 이벤트 %d 의 %s 를 거절함 (다시 안 보냄): %s", event_id, what, exc)
                self._done(event_id, what, ver)
                return
        self.error = str(exc)
        quiet = isinstance(exc, CloudHttpError) and what != "event" and exc.no_route   # 위에서 한 번 알림
        (log.debug if quiet else log.warning if tries <= 3 or tries % 20 == 0 else log.debug)(
            "클라우드 전송 실패 (이벤트 %d %s, %d번째, %d초 뒤 다시): %s", event_id, what, tries, delay, exc)
        with self._lock:
            self.db.execute("UPDATE jobs SET tries=?, next_at=? WHERE event_id=? AND what=? AND ver=?",
                            (tries, time.time() + delay, event_id, what, ver))
            self.db.commit()

    # ---- 보내기
    def _send_event(self, event_id: int) -> None:
        ev = self._get(event_id)
        if ev is None:                       # 파이에서 이미 지워짐 (보관 기간 지남)
            return
        ex = self._extras(event_id)
        body = payload(self.device_id, ev, ex.get("person_key"), self.model)
        self._post("/api/device/events", json.dumps(body, ensure_ascii=False).encode(), "application/json")
        self._send_photo(event_id, ev)
        # 행·영상은 따로 (안 보낸 내용이면)
        if ex.get("rows") is not None and not self._sent("rows_sent", event_id, _sha(ex["rows"])):
            self.enqueue(event_id, "rows")
        if ex.get("video") is not None and ex["video"].exists() \
                and not self._sent("videos_sent", event_id, _sha(ex["video"])):
            self.enqueue(event_id, "video")

    def _send_photo(self, event_id: int, ev: dict) -> None:
        if not ev.get("photo"):
            return
        with self._lock:
            if self.db.execute("SELECT 1 FROM photos_sent WHERE event_id=?", (event_id,)).fetchone():
                return
        p = self._photo(event_id)
        if p is None or not p.exists():
            return
        self._post(f"/api/device/events/{event_id}/photo", p.read_bytes(), "image/jpeg")
        t = self._thumb(p)
        if t.exists():
            self._post(f"/api/device/events/{event_id}/photo?thumb=1", t.read_bytes(), "image/jpeg")
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO photos_sent VALUES (?)", (event_id,))
            self.db.commit()
        log.info("클라우드: 이벤트 %d 사진 올림", event_id)

    def _send_rows(self, event_id: int) -> None:
        p = self._extras(event_id).get("rows")
        if p is None:
            return
        data = p.read_bytes()
        if len(data) > MAX_ROWS_BYTES:
            log.warning("이벤트 %d 의 행이 너무 큼 (%d MB) → 안 올림", event_id, len(data) >> 20)
            return
        self._post(f"/api/device/events/{event_id}/rows", data, "application/gzip")
        self._mark("rows_sent", event_id, hashlib.sha256(data).hexdigest())
        log.info("클라우드: 이벤트 %d 학습용 행 올림 (%d KB)", event_id, len(data) >> 10)

    def _send_video(self, event_id: int) -> None:
        ex = self._extras(event_id)
        p = ex.get("video")
        if p is None or not p.exists():
            return
        data = p.read_bytes()
        if len(data) > MAX_VIDEO_BYTES:
            log.warning("이벤트 %d 의 영상이 너무 큼 (%d MB) → 안 올림", event_id, len(data) >> 20)
            return
        meta = ex.get("video_meta") or {}
        q = "&".join(f"{k}={meta[k]}" for k in ("duration_s", "trigger_s") if meta.get(k) is not None)
        self._post(f"/api/device/events/{event_id}/video" + (f"?{q}" if q else ""), data, "video/mp4")
        self._mark("videos_sent", event_id, hashlib.sha256(data).hexdigest())
        log.info("클라우드: 이벤트 %d 영상 올림 (%.1f MB)", event_id, len(data) / 1e6)

    def _sent(self, table: str, event_id: int, sha: str) -> bool:
        with self._lock:
            r = self.db.execute(f"SELECT sha FROM {table} WHERE event_id=?", (event_id,)).fetchone()
        return bool(r and r[0] == sha)

    def _mark(self, table: str, event_id: int, sha: str) -> None:
        with self._lock:
            self.db.execute(f"INSERT OR REPLACE INTO {table} VALUES (?, ?)", (event_id, sha))
            self.db.commit()

    def _post(self, path: str, body: bytes, ctype: str) -> None:
        headers = {"Content-Type": ctype}
        if self.key:
            headers["X-Device-Key"] = self.key
        req = urllib.request.Request(self.url + path, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            raise CloudHttpError(path, exc.code, exc.read()[:500].decode("utf-8", "replace")) from None
