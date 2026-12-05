"""클라우드 학습 내보내기 zip → train_situation.py 가 읽는 정답 표 + 트랙 CSV.

zip 형식은 docs/CLOUD_API_VIDEO_TRAINING.md B3:
    manifest.json, labels.jsonl (사람 한 명당 한 줄), rows/<final 클라우드 id>.json.gz

만드는 것 (--out 폴더):
    cloud_<final_id>_tracks_raw.csv   레이더 행 (파이 rows 의 열 그대로 = 녹화 _tracks_raw.csv 와 같은 열)
    labels.csv                        file,situation,split,decide_s,target_id,session

    python tools/dataset_from_export.py dataset.zip --out ../sg-radar-tools/recordings/cloud_1205
    python ../sg-radar-tools/tools/behavior/train_situation.py ../sg-radar-tools/recordings/cloud_1205/labels.csv

기존 녹화 정답 표와 합치려면 labels.csv 의 줄을 그 표에 붙이고 file 을 상대 경로(cloud_1205/…)로 바꾼다
(--prefix cloud_1205/ 로 처음부터 그렇게 쓸 수 있다).
decide_s 는 비운다 (앱 정답에는 '언제부터 그 상황인지'가 없음 → 처음부터 그 상황으로 학습).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
import zipfile
from pathlib import Path

SITUATIONS = ("통과", "귀가", "외출", "방문", "배달", "장시간 체류", "배회", "반복 접근")
LABEL_COLUMNS = ("file", "situation", "split", "decide_s", "target_id", "session")
REQUIRED = ("time_s", "target_id", "x", "y")


def convert(zip_path: Path, out: Path, split: str = "train", prefix: str = "") -> dict:
    """변환하고 {"written", "skipped": [(이유, 줄)]} 를 돌려준다."""
    out.mkdir(parents=True, exist_ok=True)
    written, skipped, labels = 0, [], []
    with zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())
        for n, line in enumerate(z.read("labels.jsonl").decode("utf-8").splitlines(), 1):
            if not line.strip():
                continue
            item = json.loads(line)
            label = item.get("label")
            if label not in SITUATIONS:
                skipped.append((f"정답이 상황 이름이 아님 ({label!r})", n))
                continue
            rows_name = item.get("rows") or f"rows/{item.get('final_id')}.json.gz"
            if rows_name not in names:
                skipped.append((f"행 파일 없음 ({rows_name})", n))
                continue
            rows = json.loads(gzip.decompress(z.read(rows_name)).decode("utf-8"))
            if not rows or not all(k in rows[0] for k in REQUIRED):
                skipped.append(("행이 비었거나 time_s·target_id·x·y 가 없음", n))
                continue
            fname = f"cloud_{item.get('final_id')}_tracks_raw.csv"
            write_rows(out / fname, rows)
            labels.append({"file": prefix + fname, "situation": label, "split": split,
                           "decide_s": "", "target_id": "", "session": ""})
            written += 1
    with open(out / "labels.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=LABEL_COLUMNS)
        w.writeheader()
        w.writerows(labels)
    return {"written": written, "skipped": skipped}


def write_rows(path: Path, rows: list[dict]) -> None:
    cols = list(rows[0])
    for r in rows[1:]:
        cols += [k for k in r if k not in cols]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)          # NaN 은 "nan" 으로 써지고 situation_core 가 float("nan") 으로 읽음


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("zip", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--split", default="train", choices=("train", "test"))
    ap.add_argument("--prefix", default="", help="labels.csv 의 file 앞에 붙일 경로 (예: cloud_1205/)")
    a = ap.parse_args()
    res = convert(a.zip, a.out, a.split, a.prefix)
    print(f"{res['written']}명 → {a.out / 'labels.csv'}")
    for why, n in res["skipped"]:
        print(f"  건너뜀 labels.jsonl {n}번째 줄: {why}", file=sys.stderr)


if __name__ == "__main__":
    main()
