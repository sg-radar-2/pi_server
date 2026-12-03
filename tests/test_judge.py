"""judge.LiveJudge 의 사람 키 · 알림(촬영 이벤트) · 최종 판정 규칙 테스트.

situation_core(numpy, 모델)는 쓰지 않는다. 가짜 모듈을 넣고, 시각마다 판정 결과(트랙 목록)를
대본으로 정해 0.5초씩 tick() 을 돌린다.

    python -m unittest discover -s tests      (pi_server 폴더에서)
"""
from __future__ import annotations

import sys
import types
import unittest
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# judge 가 import 하는 situation_core 를 가짜로 (numpy·모델 없이)
_fake_core = types.ModuleType("situation_core")
_fake_core.CAMERA_PROB = 0.6
_fake_core.CAMERA_HOLD_S = 1.0
_fake_core.UNDECIDED = "판단 중"
_fake_core.model_region = lambda models: None
_fake_core.tracks_from_rows = lambda rows: list(rows)
_fake_core.analyze = lambda raw, models: list(raw)
sys.modules["situation_core"] = _fake_core

import judge  # noqa: E402

WINDOW_S = 180.0
STEP_S = 0.5


@dataclass
class Person:
    """판정 결과의 사람(이어 붙인 트랙) 하나. 시각은 수신기 시각(초)."""
    uids: list[int]
    t0: float
    end: float                        # 마지막 행 시각 (그 전까지는 지금 보이는 중)
    cams: list[tuple[float, str]] = field(default_factory=list)   # (촬영 후보 시각, 상황)
    situation: str = "장시간 체류"

    def visible(self, now: float) -> bool:
        """판정 창(최근 WINDOW_S)에 행이 남아 있는지"""
        return self.t0 <= now and self.end >= now - WINDOW_S


def _summarize(p: Person, now_t: float, region) -> dict:
    t0 = max(p.t0, now_t - WINDOW_S)  # 창 밖으로 밀려난 앞부분은 잘림
    t1 = min(p.end, now_t)
    return {
        "key": min(p.uids),
        "name": "T" + "+".join(str(u) for u in p.uids),
        "uids": list(p.uids),
        "t0": t0, "t1": t1,
        "ended": t1 < now_t - judge.GONE_S,
        "x": 0.0, "y": 1.0, "hidden": False,
        "situation": p.situation, "prob": 1.0, "still_s": 0.0, "elapsed_s": t1 - t0,
        "final": {"situation": p.situation, "prob": 1.0, "also": [], "end_situation": p.situation,
                  "behaviors": [], "reason": "", "path": ""},
        "cameras": [{"t": t, "situation": s, "prob": 1.0} for t, s in p.cams if t0 <= t <= now_t],
        "track": [],
    }


judge.summarize = _summarize


class FakeReceiver:
    """script(now) → 그 시각의 판정 결과(Person 목록, 순서 그대로)"""

    window_s = WINDOW_S

    def __init__(self, script):
        self.script = script
        self.t = 0.0
        self.ver = 0

    def now(self) -> float:
        return self.t

    def snapshot(self):
        self.ver += 1                 # 매 tick 새 프레임이 들어온다
        return [p for p in self.script(self.t) if p.visible(self.t)], self.ver


class Recorder:
    def __init__(self):
        self.cameras: list[tuple[float, dict, dict]] = []
        self.finals: list[dict] = []
        self.rx: FakeReceiver | None = None

    def on_capture(self, info, shot):
        pass

    def on_camera(self, info, shot):
        self.cameras.append((self.rx.t, info, shot))

    def on_final(self, info):
        self.finals.append(info)


def run(script, until: float) -> Recorder:
    rec = Recorder()
    rx = FakeReceiver(script)
    rec.rx = rx
    j = judge.LiveJudge(rx, models=None, settings=lambda: {}, on_capture=rec.on_capture,
                        on_camera=rec.on_camera, on_final=rec.on_final,
                        interval_s=STEP_S, final_delay_s=judge.FINAL_DELAY_S, decide_s=judge.DECIDE_S)
    rec.judge = j
    steps = int(until / STEP_S)
    for i in range(steps + 1):
        rx.t = i * STEP_S
        j.tick()
    return rec


def names(items) -> list[str]:
    return [(x[1] if isinstance(x, tuple) else x)["name"] for x in items]


class WindowEdgeFragmentTest(unittest.TestCase):
    """2026-12-03 21:27 사고: 이미 떠난 사람(T77+81)의 트랙 시작을 판정 창 끝이 깎자 두 조각으로 갈라지고,
    새 사람 키를 받은 조각이 '처음 본 사람'으로 다시 알림·최종 판정을 냈다."""

    def script(self, now: float) -> list[Person]:
        out = []
        if now < WINDOW_S:
            # 0~47초 문 앞에 있다가 떠난 한 사람 (두 등장 번호를 이어 붙임)
            out.append(Person([77, 81], 0.0, 47.0, cams=[(5.0, "장시간 체류")]))
        else:
            # 창 끝이 77 의 시작을 깎기 시작: 잇기가 바뀌어 두 조각으로 (81 조각이 먼저 나옴)
            out.append(Person([81], 15.0, 28.0, cams=[(20.0, "반복 접근")], situation="반복 접근"))
            out.append(Person([77], 0.0, 47.0, cams=[(40.0, "장시간 체류")]))
        # 그 뒤에 진짜로 새로 온 사람 (반대편 T83)
        out.append(Person([83], 200.0, 230.0, cams=[(205.0, "배회")], situation="배회"))
        return out

    def test_already_left_person_is_not_alerted_again(self):
        rec = run(self.script, until=260.0)
        self.assertEqual(names(rec.cameras), ["T77+81", "T83"])
        self.assertEqual(names(rec.finals), ["T77+81", "T83"])

    def test_first_alert_comes_after_person_leaves(self):
        rec = run(self.script, until=260.0)
        t, info, shot = rec.cameras[0]
        self.assertAlmostEqual(t, 47.0 + judge.FINAL_DELAY_S + STEP_S, delta=1.0)
        self.assertEqual(shot["situation"], "장시간 체류")


class LiveSplitTest(unittest.TestCase):
    """오래 서 있는 사람(180초 넘게)의 앞부분이 깎여 아직 보이는 두 조각으로 갈라져도 다시 알리지 않는다."""

    @staticmethod
    def script(now: float) -> list[Person]:
        if now < WINDOW_S:
            return [Person([10, 11], 0.0, 400.0, cams=[(5.0, "장시간 체류")])]
        return [Person([10], 0.0, 400.0, cams=[(181.0, "장시간 체류")]),
                Person([11], 0.0, 400.0, cams=[(182.0, "배회")], situation="배회")]

    def test_split_piece_of_alerted_person_is_not_alerted(self):
        rec = run(self.script, until=420.0)
        self.assertEqual(names(rec.cameras), ["T10+11"])
        # 처음 후보부터 DECIDE_S 모아서 한 번
        self.assertAlmostEqual(rec.cameras[0][0], 5.0 + judge.DECIDE_S, delta=1.0)


class NoOverSuppressionTest(unittest.TestCase):
    def test_short_visit_is_alerted(self):
        """잠깐 왔다 간 사람도 (사라지고 FINAL_DELAY_S 뒤) 알린다"""
        rec = run(lambda now: [Person([5], 10.0, 12.0, cams=[(11.0, "배회")], situation="배회")], until=40.0)
        self.assertEqual(names(rec.cameras), ["T5"])
        self.assertEqual(names(rec.finals), ["T5"])

    def test_uid_reused_after_window_is_new_person(self):
        """알린 사람의 등장 번호가 창에서 완전히 빠진 뒤 같은 번호로 새 사람이 오면 다시 알린다"""
        def script(now):
            out = [Person([7], 0.0, 10.0, cams=[(2.0, "배회")], situation="배회")]
            if now >= 300.0:
                out.append(Person([7], 300.0, 320.0, cams=[(305.0, "장시간 체류")]))
            return out
        rec = run(script, until=340.0)
        self.assertEqual(len(rec.cameras), 2)
        self.assertEqual(len(rec.finals), 2)

    def test_two_people_at_once_are_both_alerted(self):
        def script(now):
            return [Person([1], 0.0, 20.0, cams=[(3.0, "배회")], situation="배회"),
                    Person([2], 0.0, 25.0, cams=[(4.0, "장시간 체류")])]
        rec = run(script, until=40.0)
        self.assertEqual(sorted(names(rec.cameras)), ["T1", "T2"])

    def test_returning_person_updates_final_without_second_alert(self):
        """떠났다가 다시 와서 이어 붙은 사람: 알림은 한 번, 최종 판정은 갱신 (같은 사람 키로 다시 호출)"""
        def script(now):
            if now < 30.0:
                return [Person([20], 0.0, 10.0, cams=[(2.0, "배회")], situation="배회")]
            return [Person([20, 21], 0.0, 40.0, cams=[(2.0, "배회"), (32.0, "반복 접근")], situation="반복 접근")]
        rec = run(script, until=60.0)
        self.assertEqual(len(rec.cameras), 1)
        self.assertEqual([f["key"] for f in rec.finals], [20, 20])
        self.assertEqual(rec.finals[-1]["t1"], 40.0)

    def test_alert_memory_is_pruned(self):
        rec = run(lambda now: [Person([3], 0.0, 10.0, cams=[(2.0, "배회")], situation="배회")], until=400.0)
        self.assertEqual(len(rec.cameras), 1)
        self.assertEqual(getattr(rec.judge, "_alerted_uids", {}), {})
        self.assertEqual(getattr(rec.judge, "_fragments", {}), {})


if __name__ == "__main__":
    unittest.main()
