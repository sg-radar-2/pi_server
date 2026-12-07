"""카메라 촬영 (Camera Module 3 Wide NoIR).

서버 venv 의 numpy(2.x, 모델 파일 때문에 필요)와 시스템 picamera2 가 쓰는 numpy 가 다를 수 있어서,
picamera2 는 시스템 python3 로 도는 작은 도우미(camera_helper.py)에서 쓴다. 도우미는 카메라를 켜 둔 채로
"capture <경로>" 를 받을 때마다 바로 찍어서 촬영이 빠르다.

backend
    auto     도우미 → rpicam-still → 없음 순서로 시도
    helper   picamera2 도우미만
    rpicam   rpicam-still 명령 (매번 카메라를 켜서 1~2초 걸림)
    fake     회색 그림 (PC 에서 개발할 때)
    none     촬영 안 함

영상 (video.enabled): 이상 후보 순간 앞 pre_s + 뒤 post_s 초를 MP4 로 (record_clip).
    helper   도우미가 카메라를 계속 켜 두고 최근 몇 초를 메모리에 담아 둠 → raw H.264 → ffmpeg 로 MP4(faststart)
    fake     ffmpeg 시험 화면 (ffmpeg 가 없으면 MP4 머리만 있는 가짜 파일)
    rpicam   영상 없음 (사진만)
여러 사람이 겹쳐서 녹화 중에 또 부르면, 지금 찍는 영상을 같이 쓴다 (trigger_s 만 다름).
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger("camera")

HERE = Path(__file__).resolve().parent
THUMB_SIZE = (320, 180)
VIDEO_DEFAULTS = {"enabled": True, "width": 1280, "height": 720, "fps": 15, "bitrate": 2_000_000,
                  "pre_s": 5.0, "post_s": 7.0}


class Camera:
    def __init__(self, backend: str = "auto", width: int = 1920, height: int = 1080,
                 helper_python: str = "/usr/bin/python3", video: dict | None = None):
        self.width, self.height = width, height
        self.helper_python = helper_python
        self.video = dict(VIDEO_DEFAULTS, **(video or {}))
        self.helper_video = False            # 도우미가 "ready video" 로 답함
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._clip_lock = threading.Lock()
        self._clip: dict | None = None       # 지금 찍는 영상 {"path", "t0", "done": Event, "meta"}
        self.backend = self._choose(backend)
        self.error: str | None = None
        log.info("카메라: %s%s", self.backend, " + 영상" if self.video_ok else "")

    @property
    def video_ok(self) -> bool:
        if not self.video["enabled"]:
            return False
        return (self.backend == "helper" and self.helper_video) or self.backend == "fake"

    # ---- 고르기
    def _choose(self, want: str) -> str:
        if want in ("fake", "none"):
            return want
        if want in ("auto", "helper") and self._start_helper():
            return "helper"
        if want == "helper":
            return "none"
        if want in ("auto", "rpicam") and shutil.which("rpicam-still"):
            return "rpicam"
        return "none"

    def _start_helper(self) -> bool:
        if not Path(self.helper_python).exists():
            return False
        args = [self.helper_python, str(HERE / "camera_helper.py"), str(self.width), str(self.height)]
        v = self.video
        if v["enabled"]:
            args += [str(int(v["width"])), str(int(v["height"])), str(int(v["fps"])), str(int(v["bitrate"])),
                     str(float(v["pre_s"]))]
        try:
            self._proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, text=True, bufsize=1)
            ready = self._proc.stdout.readline().strip()
            if ready in ("ready", "ready video"):
                self.helper_video = ready == "ready video"
                if v["enabled"] and not self.helper_video:
                    log.warning("카메라 도우미가 영상을 못 켬 (사진만)")
                return True
            log.warning("카메라 도우미 시작 실패: %s", ready or "응답 없음")
        except OSError as exc:
            log.warning("카메라 도우미 실행 실패: %s", exc)
        self._kill_helper()
        return False

    def _kill_helper(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
            except OSError:
                pass
            self._proc = None

    # ---- 촬영
    @property
    def state(self) -> str:
        if self.backend == "none":
            return "none"
        return "error" if self.error else "ok"

    def capture(self, path: Path) -> bool:
        """사진을 path 에 JPEG 로 저장하고 썸네일(<이름>_thumb.jpg)도 만든다. 성공하면 True."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            ok = False
            try:
                if self.backend == "helper":
                    ok = self._capture_helper(path)
                    if not ok and shutil.which("rpicam-still"):
                        log.warning("도우미 촬영 실패 → rpicam-still 로 바꿈")
                        self._kill_helper()
                        self.backend = "rpicam"
                        ok = self._capture_rpicam(path)
                elif self.backend == "rpicam":
                    ok = self._capture_rpicam(path)
                elif self.backend == "fake":
                    ok = self._capture_fake(path)
            except Exception as exc:  # noqa: BLE001
                log.exception("촬영 오류")
                self.error = str(exc)
                return False
            self.error = None if ok else "촬영 실패"
            if ok:
                make_thumb(path)
            return ok

    def _ask_helper(self, line: str) -> str:
        """도우미에 명령 한 줄 → 답 한 줄. self._lock 을 잡고 부른다."""
        if self._proc is None or self._proc.poll() is not None:
            if not self._start_helper():
                return "err 도우미 없음"
        self._proc.stdin.write(line + "\n")
        self._proc.stdin.flush()
        return self._proc.stdout.readline().strip() or "err 응답 없음"

    def _capture_helper(self, path: Path) -> bool:
        reply = self._ask_helper(f"capture {path}")
        if reply != "ok":
            log.warning("도우미: %s", reply)
        return reply == "ok" and path.exists()

    def _capture_rpicam(self, path: Path) -> bool:
        r = subprocess.run(["rpicam-still", "-n", "-t", "1", "--width", str(self.width),
                            "--height", str(self.height), "-o", str(path)],
                           capture_output=True, timeout=15)
        if r.returncode != 0:
            log.warning("rpicam-still: %s", r.stderr.decode(errors="replace")[-300:])
        return r.returncode == 0 and path.exists()

    def _capture_fake(self, path: Path) -> bool:
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (self.width, self.height), (40, 40, 40))
        ImageDraw.Draw(img).text((40, 40), f"FAKE CAMERA {path.stem}", fill=(220, 220, 220))
        img.save(path, "JPEG", quality=85)
        return True

    # ---- 영상
    def record_clip(self, mp4: Path) -> tuple[Path, dict] | None:
        """지금 순간 기준 앞 pre_s + 뒤 post_s 영상을 mp4 에 만든다. 뒤 post_s 초를 기다리므로 촬영 스레드에서 부르지 말 것.

        (실제 영상 경로, {"duration_s", "trigger_s"}) 또는 None. 이미 찍는 중이면 그 영상을 같이 쓴다
        (경로가 mp4 와 다르고, trigger_s 는 이 호출 시점)."""
        if not self.video_ok:
            return None
        now = time.monotonic()
        with self._clip_lock:
            cur = self._clip
            if cur is None or cur["done"].is_set():
                cur = self._clip = {"path": mp4, "t0": now, "done": threading.Event(), "meta": None}
                mine = True
            else:
                mine = False
        if mine:
            try:
                cur["meta"] = self._make_clip(mp4)
            except Exception as exc:  # noqa: BLE001
                log.warning("영상 실패: %s", exc)
            finally:
                cur["done"].set()
        else:
            cur["done"].wait(float(self.video["post_s"]) + 60)
        meta = cur["meta"]
        if meta is None:
            return None
        meta = dict(meta)
        meta["trigger_s"] = round(min(meta["trigger_s"] + (now - cur["t0"]), meta["duration_s"]), 2)
        return cur["path"], meta

    def _make_clip(self, mp4: Path) -> dict | None:
        mp4.parent.mkdir(parents=True, exist_ok=True)
        v = self.video
        post = float(v["post_s"])
        if self.backend == "fake":
            return self._fake_clip(mp4)
        raw = mp4.with_suffix(".h264")
        done = Path(str(raw) + ".done")
        done.unlink(missing_ok=True)
        with self._lock:
            reply = self._ask_helper(f"clip {raw} {post}")
        if reply != "ok":
            log.warning("도우미 영상: %s", reply)
            return None
        deadline = time.monotonic() + post + 15
        while not done.exists():
            if time.monotonic() > deadline:
                log.warning("영상이 끝나지 않음: %s", raw.name)
                return None
            time.sleep(0.2)
        result = done.read_text().strip()
        done.unlink(missing_ok=True)
        if result != "ok" or not raw.exists():
            log.warning("도우미 영상: %s", result)
            return None
        try:
            ok = mux_mp4(raw, mp4, int(v["fps"]))
        finally:
            raw.unlink(missing_ok=True)
        if not ok:
            return None
        dur = probe_duration(mp4) or float(v["pre_s"]) + post
        return {"duration_s": round(dur, 2), "trigger_s": round(max(dur - post, 0.0), 2)}

    def _fake_clip(self, mp4: Path) -> dict:
        v = self.video
        dur = float(v["pre_s"]) + float(v["post_s"])
        ff = shutil.which("ffmpeg")
        ok = False
        if ff:
            r = subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                                f"testsrc=size={int(v['width'])}x{int(v['height'])}:rate={int(v['fps'])}",
                                "-t", str(dur), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                                "-movflags", "+faststart", str(mp4)], capture_output=True, timeout=60)
            ok = r.returncode == 0 and mp4.exists()
        if not ok:   # ffmpeg 없음: MP4 머리(ftyp)만 있는 가짜 (업로드 경로 시험용)
            mp4.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"\x00" * 1024)
        return {"duration_s": dur, "trigger_s": float(v["pre_s"])}

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.stdin.write("quit\n")
                self._proc.stdin.flush()
                self._proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        self._kill_helper()


def thumb_path(path: Path) -> Path:
    return path.with_name(path.stem + "_thumb.jpg")


def mux_mp4(raw: Path, mp4: Path, fps: int) -> bool:
    """raw H.264 → MP4 (다시 인코딩하지 않음, moov 를 앞에 둬서 다 받기 전에 재생 시작)

    -framerate 만 주면 ffmpeg 7 이 30fps 로 시각을 매겨 2배속 영상이 된다(15fps 192장 → 6.4초).
    -fflags +genpts -r <fps> 로 fps 에 맞춰 시각을 새로 매긴다(→ 12.8초). 2026-12-07 파이에서 확인."""
    ff = shutil.which("ffmpeg")
    if not ff:
        log.warning("ffmpeg 가 없어서 영상을 MP4 로 못 바꿈 (sudo apt install ffmpeg)")
        return False
    r = subprocess.run([ff, "-y", "-loglevel", "error", "-fflags", "+genpts", "-r", str(fps), "-i", str(raw),
                        "-c", "copy", "-movflags", "+faststart", str(mp4)], capture_output=True, timeout=60)
    if r.returncode != 0:
        log.warning("ffmpeg: %s", r.stderr.decode(errors="replace")[-300:])
    return r.returncode == 0 and mp4.exists()


def probe_duration(mp4: Path) -> float | None:
    fp = shutil.which("ffprobe")
    if not fp:
        return None
    try:
        r = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                           capture_output=True, timeout=15, text=True)
        return float(r.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def make_thumb(path: Path) -> None:
    try:
        from PIL import Image
    except ImportError:
        return
    try:
        with Image.open(path) as img:
            img.thumbnail(THUMB_SIZE)
            img.convert("RGB").save(thumb_path(path), "JPEG", quality=80)
    except OSError as exc:
        log.warning("썸네일 실패: %s", exc)


if __name__ == "__main__":  # 시험: python camera.py test.jpg [backend]  → test.jpg, test_thumb.jpg, test.mp4
    logging.basicConfig(level=logging.INFO)
    cam = Camera(sys.argv[2] if len(sys.argv) > 2 else "auto")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "test.jpg").resolve()
    print(cam.backend, cam.capture(out), out)
    if cam.video_ok:
        time.sleep(float(cam.video["pre_s"]))      # 앞부분이 메모리에 찰 때까지
        print("영상", cam.record_clip(out.with_suffix(".mp4")))
    cam.close()
