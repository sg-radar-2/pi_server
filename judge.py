"""실시간 판정 (situation_viewer.pyw 의 실시간 모드를 화면 없이 옮긴 것).

0.5초마다 수신기의 최근 행으로 situation_core.analyze 를 돌리고, 사람(이어 붙인 트랙)마다
  - 진행 중 판정과 위치  → 실시간 프레임
  - 첫 촬영 후보          → on_capture(사람, 촬영)   사진만 바로 찍음 (사람이 있을 때)
  - 첫 후보부터 DECIDE_S 지남 또는 사라짐 → on_camera(사람, 촬영)   모은 후보 중 확률이 가장 높은 것 하나
  - 사라지고 FINAL_DELAY_S 지남 → on_final(사람)   (나중에 같은 사람으로 다시 이어지면 다시 호출 = 갱신)
을 만든다.

촬영(=알림) 이벤트는 사람마다 하나다. situation_core 는 이상 상황이 바뀔 때마다(배회 → 장시간 체류 …) 촬영을
하나씩 더 내므로, 여기서 DECIDE_S 동안 모아 가장 확률 높은 상황 하나로 낸다.

사람 키: 그 사람에게 이어 붙은 등장 번호(uid) 중 가장 작은 것. 판정 창(window_s) 밖으로 처음 uid 가 밀려나거나
다른 트랙과 합쳐져 가장 작은 uid 가 바뀌어도, 앞 판정과 uid 가 겹치면 앞의 키를 그대로 쓴다.

판정 창이 밀리며 이미 떠난 사람의 트랙 앞부분이 깎이면 잇기 결과가 바뀌어 한 사람이 조각으로 갈라질 수 있다
(2026-12-03 21:27, 떠난 지 2분 넘은 사람에게 알림이 다시 나감). 그래서
  - 처음 보는 사람 키인데 이미 오래전에 끝난 트랙은 '조각'으로 보고 촬영·최종 판정을 내지 않는다.
  - 알림은 사람 키가 아니라 uid 로도 기억한다. 알린 사람의 uid 가 들어 있는 트랙은 다시 알리지 않는다
    (그 uid 의 행이 판정 창에서 다 빠질 때까지).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from typing import Callable

import situation_core as C

log = logging.getLogger("judge")

FINAL_DELAY_S = 3.0      # 사라지고 이만큼 지나야 최종 판정을 낸다 (잠깐 놓친 것과 구분)
DECIDE_S = 60.0          # 첫 촬영 후보부터 이만큼 모아서 확률이 가장 높은 상황 하나로 촬영 이벤트(알림)를 낸다
GONE_S = 0.5             # situation_core 와 같은 기준: 마지막 행이 지금보다 이만큼 앞이면 사라짐
TRACK_STEP_S = 0.2       # 이벤트에 넣는 궤적 간격
FRAGMENT_AFTER_S = 10.0  # 처음 보는 사람 키인데 사라진 지 final_delay_s + 이만큼 지났으면 조각 (판정이 이보다 오래 멈추면 놓침)

SOURCE = {"진행 중": "progress", "끝날 때": "end"}


def _num(v: float, nd: int = 2) -> float:
    v = float(v)
    return round(v, nd) if math.isfinite(v) else 0.0


def person_key(tr) -> int:
    return int(min(tr.target_ids or [tr.target_id]))


def summarize(tr, now_t: float, region) -> dict:
    """트랙 하나 → 서버가 쓰는 사람 정보 (JSON으로 바로 보낼 수 있는 값만)"""
    ix = C.SITUATION_FEATURES.index
    last = tr.sfeat[-1]
    hidden = bool(tr.hidden[-1]) if tr.hidden is not None and len(tr.hidden) else False
    # 궤적: TRACK_STEP_S 간격으로 솎음
    track, next_t = [], -1.0
    for t, x, y in zip(tr.t, tr.xs, tr.ys):
        if t >= next_t:
            track.append([_num(t, 1), _num(x), _num(y)])
            next_t = t + TRACK_STEP_S
    behaviors = [{"situation": b["situation"], "prob": _num(b["prob"]),
                  "source": SOURCE.get(b["source"], b["source"])} for b in getattr(tr, "behaviors", [])]
    return {
        "key": person_key(tr),
        "name": C.track_name(tr),
        "uids": [int(u) for u in (tr.target_ids or [tr.target_id])],
        "t0": float(tr.t_abs[0]),
        "t1": float(tr.t_abs[-1]),
        "ended": bool(tr.t_abs[-1] < now_t - GONE_S),
        "x": _num(tr.xs[-1]), "y": _num(tr.ys[-1]), "hidden": hidden,
        "situation": str(tr.sit_pred[-1]), "prob": _num(tr.sit_prob[-1]),
        "still_s": _num(last[ix("cur_still_s")], 1), "elapsed_s": _num(tr.t[-1], 1),
        "final": {
            "situation": str(tr.final_pred), "prob": _num(tr.final_prob),
            "also": list(getattr(tr, "final_also", []) or []),
            "end_situation": str(getattr(tr, "end_pred", tr.final_pred)),
            "behaviors": behaviors,
            "reason": getattr(tr, "rule_note", "") or "",
            "path": C.describe_path(tr, region),
        },
        "cameras": [dict(c) for c in tr.cameras],
        "track": track,
    }


class LiveJudge:
    def __init__(self, receiver, models, settings: Callable[[], dict],
                 on_capture: Callable[[dict, dict], None], on_camera: Callable[[dict, dict], None],
                 on_final: Callable[[dict], None],
                 interval_s: float = 0.5, final_delay_s: float = FINAL_DELAY_S, decide_s: float = DECIDE_S):
        self.rx = receiver
        self.models = models
        self.region = C.model_region(models)
        self.settings = settings
        self.on_capture = on_capture
        self.on_camera = on_camera
        self.on_final = on_final
        self.interval_s = interval_s
        self.final_delay_s = final_delay_s
        self.decide_s = decide_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._done_ver = -1
        self._cache: dict[int, dict] = {}        # 사람 키 → 마지막 정보
        self._pending: dict[int, dict] = {}      # 사람 키 → 모으는 중인 촬영 후보 {"since", "cands", "info"}
        self._alerted: dict[int, float] = {}     # 사람 키 → 촬영 이벤트를 낸 시각 (사람마다 한 번)
        self._finalized: dict[int, float] = {}   # 사람 키 → 최종 판정을 낸 t1
        self._fragments: dict[int, float] = {}   # 사람 키 → 조각으로 본 때의 t1 (촬영·최종 판정 안 함)
        self._alerted_uids: dict[int, float] = {}  # 알린 사람의 uid → 마지막으로 보인 시각
        self.people: list[dict] = []             # 지금 범위 안에 있는 사람들 (사라지지 않은)
        self.analyze_s = 0.0
        self.error: str | None = None
        self.last_run = 0.0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="judge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            t_start = time.monotonic()
            try:
                self.tick()
                self.error = None
            except Exception as exc:  # noqa: BLE001 - 판정 오류로 서버가 멈추면 안 됨
                self.error = f"{type(exc).__name__}: {exc}"
                log.exception("판정 오류")
            spent = time.monotonic() - t_start
            self._stop.wait(max(self.interval_s - spent, 0.05))

    def tick(self) -> None:
        rows, ver = self.rx.snapshot()
        now_t = self.rx.now()
        if ver == self._done_ver:
            # 새 프레임이 없어도 시간은 흐르므로, 촬영 후보 모으기와 사라진 사람의 최종 판정 대기는 계속 확인
            self._flush_pending(now_t)
            self._finalize_waiting(now_t)
            return
        self._done_ver = ver
        s = self.settings()
        C.CAMERA_PROB = float(s.get("camera_prob", C.CAMERA_PROB))
        C.CAMERA_HOLD_S = float(s.get("camera_hold_s", C.CAMERA_HOLD_S))

        t0 = time.perf_counter()
        raw = C.tracks_from_rows(rows) if rows else []
        for tr in raw:
            tr.session_end = now_t          # 지금 시각이 '녹화 끝': 사라진 사람을 사라졌다고 봄
        result = C.analyze(raw, self.models) if raw else []
        self.analyze_s = time.perf_counter() - t0
        self.last_run = time.monotonic()
        if self.analyze_s > 1.0:
            log.warning("판정에 %.2f초 걸림 (window_s 를 줄이는 것을 고려)", self.analyze_s)

        uid_key = {u: k for k, inf in self._cache.items() for u in inf["uids"]}
        seen: set[int] = set()
        active: list[dict] = []
        for tr in result:
            if getattr(tr, "out_of_range", False):
                continue
            info = summarize(tr, now_t, self.region)
            # 앞 판정과 uid 가 겹치면 앞의 키를 쓴다 (처음 uid 가 창 밖으로 밀려나도 같은 사람). 조각 키보다 사람 키 먼저
            prev = sorted({uid_key[u] for u in info["uids"] if u in uid_key} - seen,
                          key=lambda k: (k in self._fragments, k))
            if prev:
                info["key"] = prev[0]
                for k in prev[1:]:                # 앞에서 두 사람이던 트랙이 하나로 합쳐짐
                    self._merge(k, prev[0])
            else:
                if info["key"] in seen or info["key"] in self._cache:
                    # 앞 키를 다른 트랙이 이미 가져감 (한 사람이 둘로 갈라짐): 겹치지 않는 새 키
                    info["key"] = next((u for u in sorted(info["uids"]) if u not in seen and u not in self._cache),
                                       max(seen | set(self._cache)) + 1)
                if info["ended"] and now_t - info["t1"] > self.final_delay_s + FRAGMENT_AFTER_S:
                    # 처음 보는데 이미 오래전에 끝남: 판정 창이 깎여 갈라진, 이미 처리한 사람의 조각
                    self._fragments[info["key"]] = info["t1"]
                    if info["cameras"]:
                        log.warning("%.0f초 전에 끝난 트랙 조각 %s: 촬영·최종 판정 안 함 (판정이 그만큼 멈췄다면 놓친 사람)",
                                    now_t - info["t1"], info["name"])
            key = info["key"]
            if key in self._fragments and info["t1"] > self._fragments[key]:
                del self._fragments[key]          # 새 행이 이어 붙음: 다시 온 사람
            seen.add(key)
            self._cache[key] = info
            if key in self._alerted:
                self._remember_alerted(info)
            self._collect(info)
            if not info["ended"]:
                active.append(info)
        # 판정 창(window_s) 밖으로 밀려나 결과에서 빠진 사람: 마지막 정보로 최종 판정
        for key in [k for k in self._cache if k not in seen]:
            info = self._cache.pop(key)
            self._alerted.pop(key, None)          # 다시 나타나도 uid 로 기억함 (_alerted_uids)
            if self._fragments.pop(key, None) is not None:
                continue
            self._decide(key, now_t, force=True)
            if self._finalized.get(key, -math.inf) < info["t1"]:
                info["ended"] = True
                self._finalized[key] = info["t1"]
                self.on_final(info)
        self._flush_pending(now_t)
        self._finalize_waiting(now_t)
        with self._lock:
            self.people = active
        self._prune(now_t)

    # ---- 촬영 이벤트: 사람마다 하나
    def _merge(self, old: int, into: int) -> None:
        """old 키의 사람이 into 에 합쳐짐: 최종 판정 없이 지우고 알림 기록·후보를 넘긴다."""
        self._cache.pop(old, None)
        self._fragments.pop(old, None)
        p = self._pending.pop(old, None)
        if old in self._alerted:               # 이미 알린 사람: 합쳐진 쪽도 다시 알리지 않음
            self._alerted.setdefault(into, self._alerted.pop(old))
            self._pending.pop(into, None)
            return
        if p is not None and into not in self._alerted:
            q = self._pending.setdefault(into, p)
            if q is not p:
                q["since"] = min(q["since"], p["since"])
                for s, v in p["cands"].items():
                    q["cands"][s] = max(q["cands"].get(s, 0.0), v)

    def _collect(self, info: dict) -> None:
        """촬영 후보를 모은다. 첫 후보 때 사진만 바로 찍어 둔다 (나중엔 사람이 없을 수 있음)."""
        key = info["key"]
        if key in self._alerted or key in self._fragments or not info["cameras"]:
            return
        if any(u in self._alerted_uids for u in info["uids"]):
            # 이미 알린 사람에게서 갈라져 나온 트랙 (오래 서 있어 앞부분이 깎임 등): 다시 알리지 않는다
            self._pending.pop(key, None)
            self._alerted[key] = info["t1"]
            self._remember_alerted(info)
            return
        p = self._pending.get(key)
        if p is None:
            first = min(info["cameras"], key=lambda c: c["t"])
            p = self._pending[key] = {"since": float(first["t"]), "cands": {}}
            self.on_capture(info, first)
        p["info"] = info
        cands = p["cands"]
        for c in info["cameras"]:
            cands[c["situation"]] = max(cands.get(c["situation"], 0.0), float(c["prob"]))
        # 촬영 뒤에도 확률이 더 올랐으면 그 값 (이어진 동안의 최고 확률)
        for b in info["final"]["behaviors"]:
            if b["situation"] in cands:
                cands[b["situation"]] = max(cands[b["situation"]], float(b["prob"]))

    def _decide(self, key: int, now_t: float, force: bool = False) -> None:
        p = self._pending.get(key)
        if p is None:
            return
        info = p["info"]
        gone = info["ended"] and now_t - info["t1"] >= self.final_delay_s
        if not (force or gone or now_t - p["since"] >= self.decide_s):
            return
        del self._pending[key]
        self._alerted[key] = now_t
        situation, prob = max(p["cands"].items(), key=lambda kv: kv[1])
        self._remember_alerted(info)
        self.on_camera(info, {"t": now_t, "situation": situation, "prob": prob,
                              "collected_s": round(now_t - p["since"], 1), "cands": dict(p["cands"])})

    def _remember_alerted(self, info: dict) -> None:
        """알린 사람의 uid 들을 마지막으로 보인 시각과 함께 기억 (갈라진 조각도 같은 사람으로 알아봄)"""
        for u in info["uids"]:
            self._alerted_uids[u] = max(self._alerted_uids.get(u, -math.inf), float(info["t1"]))

    def _flush_pending(self, now_t: float) -> None:
        for key in list(self._pending):
            self._decide(key, now_t)

    def _finalize_waiting(self, now_t: float) -> None:
        for key, info in list(self._cache.items()):
            if not info["ended"] or now_t - info["t1"] < self.final_delay_s or key in self._fragments:
                continue
            if self._finalized.get(key, -math.inf) >= info["t1"]:
                continue                       # 이미 냈고 그 뒤로 새 행이 없음 (창에 깎여 짧아진 것도 다시 안 냄)
            self._decide(key, now_t, force=True)   # 촬영 이벤트가 최종 판정보다 먼저
            self._finalized[key] = info["t1"]
            self.on_final(info)

    def _prune(self, now_t: float) -> None:
        horizon = now_t - 2 * self.rx.window_s
        for k in [k for k, t in self._alerted.items() if t < horizon and k not in self._cache]:
            del self._alerted[k]
        for k in [k for k, t in self._finalized.items() if t < horizon]:
            del self._finalized[k]
        # 그 uid 의 행이 판정 창에서 다 빠지면 더는 나타날 수 없음
        gone = now_t - self.rx.window_s - 1.0
        for u in [u for u, t in self._alerted_uids.items() if t < gone]:
            del self._alerted_uids[u]

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.people)
