"""영상·학습용 행: store 의 영상 연결, cloud 의 rows/video 올리기, 내보내기 zip 변환, 가짜 카메라 영상.

판정 코드(numpy·모델)·카메라 없이 돈다. 클라우드는 이 파일 안의 작은 HTTP 서버로 흉내 낸다.
    python -m unittest discover -s tests      (pi_server 폴더에서)
"""
from __future__ import annotations

import gzip
import io
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))

import camera  # noqa: E402
import cloud  # noqa: E402
import dataset_from_export  # noqa: E402
from store import Store  # noqa: E402

TZ = ZoneInfo("Asia/Seoul")
ROWS = [{"session": "실시간", "time_s": 10.0 + i * 0.05, "frame_id": i, "target_id": 7, "radar_id": 3,
         "x": 0.1 * i, "y": 1.0, "status": 2, "n_points": 5,
         "doppler_mean": float("nan") if i == 0 else 0.1, "doppler_abs_mean": 0.1, "doppler_std": 0.0}
        for i in range(5)]


def camera_ev(t: str) -> dict:
    return {"kind": "camera", "person": "T7", "t": t, "started_at": t, "ended_at": None,
            "situation": "배회", "prob": 0.9, "abnormal": True, "label": None}


def final_ev(t: str) -> dict:
    return {"kind": "final", "person": "T7", "t": t, "started_at": t, "ended_at": t, "situation": "배회",
            "prob": 0.9, "abnormal": True, "also": [], "end_situation": "통과", "behaviors": [],
            "reason": "", "path": "", "label": None, "track": [[0.0, 0.1, 1.0]]}


class StoreVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir, TZ)
        self.t = datetime.now(TZ).isoformat(timespec="milliseconds")

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def _video(self, cid: int) -> Path:
        p = self.store.video_path(cid, datetime.now(TZ))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00\x00\x00\x18ftypisom")
        return p

    def test_video_before_camera_event_then_final_copies_it(self):
        cid = self.store.reserve_id()
        ids = self.store.set_video(cid, "B:7", self._video(cid), {"duration_s": 12.0, "trigger_s": 5.0})
        self.assertEqual(ids, [])                          # camera 이벤트가 아직 비어 있음
        self.store.put_camera(cid, "B:7", camera_ev(self.t), None)
        self.assertTrue(self.store.get(cid)["video"])
        self.assertEqual(self.store.get(cid)["video_duration_s"], 12.0)
        fin, _ = self.store.upsert_final("B:7", final_ev(self.t), ROWS)
        self.assertTrue(fin["video"])
        ex = self.store.cloud_extras(fin["id"])
        self.assertEqual(ex["person_key"], "B:7")
        self.assertEqual(ex["video_meta"]["trigger_s"], 5.0)
        self.assertTrue(ex["rows"].exists())
        self.assertIsNone(self.store.cloud_extras(cid)["rows"])   # 행은 final 만

    def test_video_after_final_updates_both(self):
        cid = self.store.reserve_id()
        self.store.put_camera(cid, "B:7", camera_ev(self.t), None)
        fin, _ = self.store.upsert_final("B:7", final_ev(self.t), None)
        self.assertFalse(fin["video"])
        ids = self.store.set_video(cid, "B:7", self._video(cid), {"duration_s": 12.0, "trigger_s": 5.0})
        self.assertEqual(sorted(ids), sorted([cid, fin["id"]]))
        self.assertTrue(self.store.get(fin["id"])["video"])

    def test_old_db_gets_new_columns(self):
        self.store.db.close()
        d = self.dir / "old"
        d.mkdir()
        db = sqlite3.connect(d / "doorradar.db")
        db.executescript("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, "
                         "person_key TEXT NOT NULL, t TEXT NOT NULL, abnormal INTEGER NOT NULL, data TEXT NOT NULL, "
                         "photo TEXT);")
        db.execute("INSERT INTO events (kind, person_key, t, abnormal, data) VALUES ('final', 'A:1', ?, 1, ?)",
                   (self.t, json.dumps(final_ev(self.t))))
        db.commit()
        db.close()
        self.store = Store(d, TZ)
        ev = self.store.get(1)
        self.assertFalse(ev["video"])
        self.assertIsNone(ev["video_duration_s"])


class FakeCloud(BaseHTTPRequestHandler):
    routes = {"events", "photo", "rows", "video"}
    known: set[int] = set()
    log: list[tuple[str, int]] = []
    bodies: dict[str, bytes] = {}

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        path = self.path.split("?")[0]
        parts = path.strip("/").split("/")          # api device events [id] [what]
        what = parts[4] if len(parts) > 4 else "events"
        if what not in self.routes:
            return self._send(404, {"detail": "Not Found"})
        if what == "events":
            ev = json.loads(body)
            self.known.add(ev["edge_event_id"])
            self.bodies["events"] = body
            self.log.append(("events", ev["edge_event_id"]))
            return self._send(200, {"ok": True})
        eid = int(parts[3])
        if eid not in self.known:
            return self._send(404, {"error": "not_found", "message": "이벤트 먼저"})
        self.log.append((what, eid))
        self.bodies[self.path] = body
        return self._send(200, {"ok": True})

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class CloudUploadTest(unittest.TestCase):
    def setUp(self):
        FakeCloud.routes = {"events", "photo", "rows", "video"}
        FakeCloud.known, FakeCloud.log, FakeCloud.bodies = set(), [], {}
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeCloud)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir, TZ)
        t = datetime.now(TZ).isoformat(timespec="milliseconds")
        cid = self.store.reserve_id()
        self.store.put_camera(cid, "B:7", camera_ev(t), None)
        p = self.store.video_path(cid, datetime.now(TZ))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 100)
        fin, _ = self.store.upsert_final("B:7", final_ev(t), ROWS)
        self.store.set_video(cid, "B:7", p, {"duration_s": 12.0, "trigger_s": 5.0})
        self.cid, self.fid = cid, fin["id"]
        self.client = cloud.CloudClient({"url": f"http://127.0.0.1:{self.srv.server_port}", "device_key": "k",
                                         "timeout_s": 5}, self.dir, self.store.get, self.store.photo_file,
                                        camera.thumb_path, extras=self.store.cloud_extras, model="m.pkl")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.client.db.close()
        self.store.db.close()
        self.tmp.cleanup()

    def drain(self, limit: int = 20) -> None:
        """지금 할 수 있는 일을 다 한다 (나중으로 미룬 일은 남김)"""
        for _ in range(limit):
            with self.client._lock:
                r = self.client.db.execute("SELECT MIN(next_at) FROM jobs").fetchone()[0]
            if r is None or r > time.time():
                return
            self.client.run_once()

    def jobs(self) -> dict:
        with self.client._lock:
            return {(e, w): n for e, w, n in self.client.db.execute("SELECT event_id, what, next_at FROM jobs")}

    def test_final_sends_event_rows_video_once(self):
        self.client.enqueue(self.fid)
        self.drain()
        self.assertEqual(FakeCloud.log, [("events", self.fid), ("rows", self.fid), ("video", self.fid)])
        body = json.loads(FakeCloud.bodies["events"])
        self.assertEqual((body["person_key"], body["model"]), ("B:7", "m.pkl"))
        self.assertEqual(json.loads(gzip.decompress(FakeCloud.bodies[f"/api/device/events/{self.fid}/rows"]))[1]["x"],
                         0.1)
        self.assertIn(f"/api/device/events/{self.fid}/video?duration_s=12.0&trigger_s=5.0", FakeCloud.bodies)
        self.assertEqual(self.jobs(), {})
        FakeCloud.log.clear()
        self.client.enqueue(self.fid)                    # 정답만 바뀐 것처럼 다시: 행·영상은 같으니 안 보냄
        self.drain()
        self.assertEqual(FakeCloud.log, [("events", self.fid)])

    def test_camera_event_sends_video_not_rows(self):
        self.client.enqueue(self.cid)
        self.drain()
        self.assertEqual(FakeCloud.log, [("events", self.cid), ("video", self.cid)])

    def test_missing_route_does_not_block_event(self):
        FakeCloud.routes = {"events", "photo"}           # 지금 클라우드처럼 rows·video 없음
        self.client.enqueue(self.fid)
        self.drain()
        self.assertEqual(FakeCloud.log, [("events", self.fid)])
        jobs = self.jobs()
        self.assertEqual(set(jobs), {(self.fid, "rows"), (self.fid, "video")})
        self.assertTrue(all(n > time.time() + 5 * 3600 for n in jobs.values()))   # 6시간 뒤

    def test_event_missing_on_cloud_resends_event(self):
        self.client.enqueue(self.fid, "rows")            # 이벤트를 안 보낸 채로 행부터
        self.client.run_once()
        self.assertIn((self.fid, "event"), self.jobs())
        self.drain()
        self.assertEqual(FakeCloud.log[0], ("events", self.fid))
        self.assertIn(("rows", self.fid), FakeCloud.log)


class DatasetTest(unittest.TestCase):
    def test_zip_to_labels_and_tracks(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("manifest.json", "{}")
            lines = [{"final_id": 812, "label": "배달", "rows": "rows/812.json.gz"},
                     {"final_id": 813, "label": "배달", "rows": "rows/813.json.gz"},     # 행 없음
                     {"final_id": 814, "label": "모름", "rows": "rows/814.json.gz"}]    # 이상한 정답
            z.writestr("labels.jsonl", "\n".join(json.dumps(x, ensure_ascii=False) for x in lines))
            z.writestr("rows/812.json.gz", gzip.compress(json.dumps(ROWS, allow_nan=True).encode()))
            z.writestr("rows/814.json.gz", gzip.compress(json.dumps(ROWS, allow_nan=True).encode()))
        with tempfile.TemporaryDirectory() as tmp:
            zp = Path(tmp) / "d.zip"
            zp.write_bytes(buf.getvalue())
            res = dataset_from_export.convert(zp, Path(tmp) / "out", prefix="cloud/")
            self.assertEqual(res["written"], 1)
            self.assertEqual(len(res["skipped"]), 2)
            labels = (Path(tmp) / "out" / "labels.csv").read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(labels[0], "file,situation,split,decide_s,target_id,session")
            self.assertEqual(labels[1], "cloud/cloud_812_tracks_raw.csv,배달,train,,,")
            csv_lines = (Path(tmp) / "out" / "cloud_812_tracks_raw.csv").read_text(encoding="utf-8").splitlines()
            self.assertTrue(csv_lines[0].startswith("session,time_s,frame_id,target_id,radar_id,x,y"))
            self.assertIn("nan", csv_lines[1])
            self.assertEqual(len(csv_lines), 1 + len(ROWS))


class FakeCameraClipTest(unittest.TestCase):
    def test_fake_clip_and_shared_trigger(self):
        cam = camera.Camera("fake", video={"pre_s": 1.0, "post_s": 1.0, "width": 320, "height": 180})
        self.assertTrue(cam.video_ok)
        with tempfile.TemporaryDirectory() as tmp:
            res = cam.record_clip(Path(tmp) / "a.mp4")
            self.assertIsNotNone(res)
            path, meta = res
            self.assertEqual(path.read_bytes()[4:8], b"ftyp")
            self.assertEqual(meta["trigger_s"], 1.0)
        self.assertFalse(camera.Camera("none").video_ok)
        self.assertFalse(camera.Camera("fake", video={"enabled": False}).video_ok)


if __name__ == "__main__":
    unittest.main()
