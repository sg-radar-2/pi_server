"""카메라 도우미: 시스템 python3 (picamera2 가 깔린 쪽)로 실행한다. camera.py 가 띄운다.

    /usr/bin/python3 camera_helper.py 1920 1080                       사진만
    /usr/bin/python3 camera_helper.py 1920 1080 1280 720 15 2000000 5  사진 + 영상 (영상 크기, fps, 비트레이트, 앞 초)

stdin 명령 (한 줄씩), stdout 응답 (한 줄씩)
    capture <경로.jpg>          → ok | err <이유>
    clip <경로.h264> <뒤 초>    → ok | busy | err <이유>
        ok 는 바로 답한다. 메모리에 담아 둔 앞부분부터 파일에 쓰기 시작해서 <뒤 초> 뒤에 멈추고,
        끝나면 <경로.h264>.done 파일을 만든다 (내용 ok 또는 err <이유>). camera.py 가 이 파일을 기다린다.
    quit

처음에 카메라를 켜고 "ready video" (영상 됨) 또는 "ready" (사진만) 를 한 줄 쓴다.

영상: 카메라를 계속 켜 두고 H.264 로 인코딩한 최근 (앞 초 + 1)초를 메모리(CircularOutput)에 돌려 담는다.
파일은 키프레임부터 시작하므로 키프레임을 1초마다 넣는다(iperiod = fps). 그래서 실제 앞부분은 앞 초 ~ 앞 초 + 1.
fps 를 고정해야 raw H.264 → MP4 로 바꿀 때 재생 속도가 맞는다 (밤에 노출이 길어도 fps 가 안 떨어지게).
사진은 같은 카메라의 main 스트림(1920×1080)에서, 영상은 lores 스트림(1280×720)을 인코딩한다.
lores 인코딩이 안 되는 환경이면 main 하나를 영상 크기로 열고 사진도 그 크기로 찍는다.
"""
import sys
import threading
import time
from pathlib import Path


def open_camera(width, height, video):
    from picamera2 import Picamera2
    cam = Picamera2()
    if not video:
        cam.configure(cam.create_still_configuration(main={"size": (width, height)}))
        cam.start()
        return cam, None
    from picamera2.encoders import H264Encoder
    from picamera2.outputs import CircularOutput
    vw, vh, fps, bitrate, pre_s = video
    controls = {"FrameRate": fps}
    try:
        cfg = cam.create_video_configuration(main={"size": (width, height)}, lores={"size": (vw, vh)},
                                             encode="lores", controls=controls)
        cam.configure(cfg)
    except Exception:  # noqa: BLE001 - lores 를 못 쓰면 main 하나로
        cam.configure(cam.create_video_configuration(main={"size": (vw, vh)}, controls=controls))
    encoder = H264Encoder(bitrate=bitrate, repeat=True, iperiod=fps)
    circ = CircularOutput(buffersize=int((pre_s + 1) * fps))
    cam.start_recording(encoder, circ)
    return cam, circ


class Clipper:
    """CircularOutput 을 파일로 한 번에 하나씩 쏟아 낸다."""

    def __init__(self, circ):
        self.circ = circ
        self.busy = False
        self.lock = threading.Lock()

    def start(self, path: str, post_s: float) -> str:
        with self.lock:
            if self.busy:
                return "busy"
            try:
                self.circ.fileoutput = path
                self.circ.start()
            except Exception as exc:  # noqa: BLE001
                return f"err {type(exc).__name__}: {exc}"
            self.busy = True
        threading.Thread(target=self._finish, args=(path, post_s), daemon=True).start()
        return "ok"

    def _finish(self, path: str, post_s: float) -> None:
        time.sleep(post_s)
        result = "ok"
        with self.lock:
            try:
                self.circ.stop()
            except Exception as exc:  # noqa: BLE001
                result = f"err {type(exc).__name__}: {exc}"
            self.busy = False
        Path(path + ".done").write_text(result)


def main() -> None:
    a = sys.argv[1:]
    width = int(a[0]) if len(a) > 0 else 1920
    height = int(a[1]) if len(a) > 1 else 1080
    video = None
    if len(a) >= 7:
        video = (int(a[2]), int(a[3]), int(a[4]), int(a[5]), float(a[6]))
    try:
        cam, circ = open_camera(width, height, video)
        time.sleep(1.0)                      # 노출·화이트밸런스가 자리 잡을 시간
    except Exception as exc:  # noqa: BLE001
        if video is None:
            print(f"err {type(exc).__name__}: {exc}", flush=True)
            return
        try:                                 # 영상이 안 되면 사진만이라도
            cam, circ = open_camera(width, height, None)
            time.sleep(1.0)
        except Exception as exc2:  # noqa: BLE001
            print(f"err {type(exc2).__name__}: {exc2}", flush=True)
            return
    clipper = Clipper(circ) if circ is not None else None
    print("ready video" if clipper else "ready", flush=True)
    for line in sys.stdin:
        cmd, _, arg = line.strip().partition(" ")
        if cmd == "quit":
            break
        try:
            if cmd == "capture" and arg:
                cam.capture_file(arg)
                print("ok", flush=True)
            elif cmd == "clip" and arg and clipper:
                path, _, post = arg.rpartition(" ")
                print(clipper.start(path, float(post)), flush=True)
            else:
                print("err bad command", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"err {type(exc).__name__}: {exc}", flush=True)
    try:
        if circ is not None:
            cam.stop_recording()
        else:
            cam.stop()
    finally:
        cam.close()


if __name__ == "__main__":
    main()
