# 클라우드 추가 요청: 이벤트 영상 · 재학습 데이터

2026-12-05 · 앱·파이 담당 → 클라우드 담당 · 기준 코드 `rad2-cloud-backend` `origin/main` `dfa4a1b`

기존 API(`CLOUD_API.md`, 앱 SPEC 9.0)는 **바꾸지 않고 더하기만** 합니다. 두 가지를 부탁드립니다.

| | 무엇 | 왜 |
|---|---|---|
| A | 이상 상황 **전후 영상**(약 12초) 받기·보관·앱에 재생 URL 주기 | 사진 대신 영상으로 보여 주기로 함. 영상 원본은 **클라우드가 보관**하고 폰은 볼 때 스트리밍, 원할 때만 다운로드 |
| B | 학습용 **레이더 행** 받기 + 정답과 묶어 **내보내기** | 정답(`label`)은 클라우드 DB에만 있고, 학습에 필요한 레이더 행은 파이에만 있음. 둘을 클라우드에서 합쳐야 다시 학습할 수 있음 |

파이 쪽은 이 문서대로 만들어 두었습니다(2026-12-05, `cloud.py`). 클라우드에 경로가 아직 없으면 파이는 이벤트·사진은 지금처럼 올리고, 영상·행만 6시간마다 다시 시도합니다. 그래서 **클라우드에 경로가 생기면 따로 맞출 것 없이 자동으로 올라오기 시작합니다.**

**순서 제안: B를 먼저** 해 주세요. 작고(테이블 하나, API 둘), 파이는 행을 30일만 두므로 빨리 받기 시작할수록 학습 데이터가 많이 남습니다.

---

## A. 이벤트 영상

### 개요

```
파이: 카메라를 계속 켜 두고 최근 몇 초를 메모리에 돌려 담음
  └ 이상 후보 순간(지금 사진 찍는 순간) 기준 앞 5초 + 뒤 7초 → MP4 한 개
     ├ 정지 사진 JPEG + 썸네일 → 지금처럼 /photo (바뀌는 것 없음)
     └ MP4 → 새 API /video
클라우드: MP4를 오브젝트 스토리지에 보관(기본 30일), 앱에는 재생 URL을 줌
앱: 목록·상세에는 썸네일, 누르면 URL로 스트리밍 재생, "다운로드"로 폰 갤러리에 저장
```

| 항목 | 값 |
|---|---|
| 형식 | MP4 (H.264, 소리 없음), `moov`를 앞에 둠(faststart: 다 받기 전에 재생 시작) |
| 크기 | 1280×720, 약 12초, **보통 2~4MB, 최대 20MB** |
| 개수 | 이상 상황이 나온 사람마다 1개 (정상 상황은 영상 없음) |

### A1. 파이 → 클라우드: `POST /api/device/events/{edge_event_id}/video`

사진 API와 같은 방식입니다.

- 헤더: `X-Device-Key`, `Content-Type: video/mp4`. 본문은 MP4 바이트 그대로(multipart 아님).
- 쿼리(선택): `duration_s`(영상 길이, 초), `trigger_s`(영상 안에서 이상 후보 순간, 초. 보통 5.0)
  - 예: `/api/device/events/101/video?duration_s=12.0&trigger_s=5.0`
- **이벤트(`POST /api/device/events`)가 먼저** 와야 합니다. 없으면 `404 not_found` → 파이가 이벤트부터 다시 보냅니다.
- 응답: `2xx` + 자유 본문(예: `{"ok": true, "id": <클라우드 id>, "bytes": 3145728, "changed": true}`).
- 오류: `401`(키), `415`(`video/mp4` 아님), `413`(20MB 초과), `400`(MP4 아님: 바이트 4~8이 `ftyp`가 아니면).
- **같은 요청이 여러 번 올 수 있습니다** (실패 재전송, 그리고 아래 camera/final 공유). 같은 내용이면 결과가 같아야 합니다.
- **camera 이벤트와 그 사람의 final 이벤트는 같은 영상**을 씁니다. 같은 MP4가 서로 다른 `edge_event_id`로 두 번 옵니다.
  → 저장 키를 `sha256`으로 잡으면(`videos/rad2pi/<sha256>.mp4`) 실제 파일은 하나만 남습니다.
- 영상은 이벤트보다 **늦게** 올 수 있습니다(뒤 7초를 찍고 인코딩해야 해서). 그동안 이벤트는 `video: false`입니다.
  - 영상을 저장하면 그 이벤트를 `/ws/live`로 **다시 한 번 `event` 메시지로** 보내 주세요(`publish_stored_event` 재사용). 상세 화면을 보고 있던 앱이 바로 재생 버튼을 켭니다.

저장 뒤 `events`에 채울 값:

```sql
ALTER TABLE events ADD COLUMN IF NOT EXISTS video BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE events ADD COLUMN IF NOT EXISTS video_key TEXT;              -- 예: r2:videos/rad2pi/<sha256>.mp4
ALTER TABLE events ADD COLUMN IF NOT EXISTS video_bytes INTEGER;
ALTER TABLE events ADD COLUMN IF NOT EXISTS video_duration_s DOUBLE PRECISION;
ALTER TABLE events ADD COLUMN IF NOT EXISTS video_trigger_s DOUBLE PRECISION;
ALTER TABLE events ADD COLUMN IF NOT EXISTS video_uploaded_at TIMESTAMPTZ;
```

`POST /api/device/events`의 `DO UPDATE`는 지금처럼 `video*` 칸을 건드리지 않아야 합니다(`photo_key`와 같은 이유).

### A2. 앱 → 클라우드: `GET /api/events/{id}/video`

- 인증: 다른 앱 API처럼 `Authorization: Bearer <앱 토큰>`. `{id}`는 클라우드 이벤트 id.
- 응답 `200`:

```json
{
  "url": "https://<버킷>.r2.cloudflarestorage.com/videos/rad2pi/3f9a...mp4?X-Amz-Signature=...",
  "expires_at": "2026-12-05T13:20:00+00:00",
  "bytes": 3145728,
  "duration_s": 12.0,
  "trigger_s": 5.0
}
```

- 없으면 `404 not_found`(이벤트), `404 no_video`(영상 없음 또는 보관 기간 지나 지움).
- **영상 바이트가 아니라 URL을 주는 이유**
  - 동영상 플레이어는 앞부분부터 끊어 받으며(HTTP Range) 재생합니다. 오브젝트 스토리지의 서명 URL은 이걸 그냥 지원합니다.
  - 서명 URL에는 `Authorization` 헤더를 붙이지 않습니다(S3/R2는 서명과 헤더 인증이 같이 오면 거절). 그래서 앱은 받은 URL을 헤더 없이 엽니다.
  - URL 유효 시간은 **1시간 이상**으로 해 주세요. 앱은 재생·다운로드할 때마다 이 API를 다시 부릅니다.
- **앱은 `url`을 내용 모르는 주소로만 씁니다.** 그래서 저장소를 바꿔도 앱은 그대로입니다.
  - 예: 처음엔 Render 디스크에 두고 `url`을 클라우드 자신의 `/api/videos/<서명된 짧은 토큰>.mp4`로 줘도 됩니다. 이 경우 그 경로가 `Range` 요청에 `206`으로 답해야 합니다(FastAPI `FileResponse`는 지원).

### A3. 이벤트 JSON에 더할 필드

`GET /api/events`, `GET /api/events/{id}`, `/ws/live`의 `event`에 더해 주세요. 빼거나 바꾸는 필드는 없습니다.

| 필드 | 형식 | 설명 |
|---|---|---|
| `video` | bool | 재생할 영상이 있으면 `true`. 지운 뒤에는 `false` |
| `video_duration_s` | 숫자 / `null` | 영상 길이 |

### A4. 보관과 삭제

- 영상은 **클라우드가 원본 보관소**입니다. 폰은 자동으로 받지 않습니다(사용자가 "다운로드"를 누를 때만).
- 보관 기간: 환경변수 `RAD2_VIDEO_KEEP_DAYS`, 기본 **30일**. 지나면 오브젝트를 지우고 `video = false`, `video_key = NULL`.
  - camera·final이 같은 `video_key`를 쓰므로, **그 키를 쓰는 이벤트가 모두 기간을 넘었을 때** 지워 주세요.
  - 하루 한 번이면 충분합니다(Render Cron Job, 또는 서버 시작 시 + 24시간마다).
- 사진(`event_photos`)·사진 pending/ack는 지금 그대로입니다. 썸네일과 정지 사진은 계속 폰이 받아 보관합니다.

### A5. 저장소: 오브젝트 스토리지 추천

PostgreSQL `bytea`에 영상을 넣는 것은 권하지 않습니다.

| | 하루 이상 상황 10건 × 3MB 가정 | |
|---|---|---|
| 30일 보관 | 약 0.9GB | Render 무료 PostgreSQL(1GB)이 영상만으로 참 |
| 90일 보관 | 약 2.7GB | |

- 추천: **Cloudflare R2** (S3 호환, 10GB 무료, 내려받기 요금 없음). `boto3`로 `put_object`, `generate_presigned_url('get_object', ExpiresIn=3600)`.
- Render 환경변수(예): `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`. **git에 넣지 말아 주세요.**
- 버킷은 비공개로 두고 서명 URL로만 열리게 해 주세요(현관 영상이라 개인정보).
- 다른 저장소(Supabase Storage, S3, Render 디스크)를 써도 A2의 응답 형식만 같으면 됩니다.

### A6. 확인용 curl

```bash
# 이벤트 먼저 (CLOUD_API.md 의 예), 그다음
curl -X POST "https://rad2-cloud.onrender.com/api/device/events/1/video?duration_s=12&trigger_s=5" \
  -H "X-Device-Key: $KEY" -H "Content-Type: video/mp4" --data-binary @test.mp4

curl -H "Authorization: Bearer $APP_TOKEN" https://rad2-cloud.onrender.com/api/events/<클라우드 id>/video
# → url 을 브라우저에서 열어 재생되는지
```

---

## B. 재학습 데이터

### 왜 필요한가

```
앱 ──정답──▶ 클라우드 DB (events.label)        ← 파이에는 전달 안 됨
파이 ──────▶ rows/<날짜>/<id>.json.gz (레이더 행) ← 클라우드에는 없음
```

모델을 다시 학습하려면 "이 사람의 레이더 행 + 사용자가 고른 정답"이 한 쌍으로 필요합니다.
그래서 파이가 행을 클라우드로 올리고, 클라우드는 정답이 붙은 것만 묶어서 내보내 주시면 됩니다.
**학습 자체는 저희가 손으로 합니다**(내보낸 zip을 받아 `train_situation.py` 실행). 클라우드에서 학습을 돌릴 필요는 없습니다.

### B1. 이벤트 본문에 더하는 필드 (`POST /api/device/events`)

파이가 camera·final 모두에 다음 두 필드를 더해서 보냅니다. 지금 `DeviceEvent`는 모르는 필드를 무시하므로 **파이가 먼저 보내도 깨지지 않습니다.**

| 필드 | 형식 | 설명 |
|---|---|---|
| `person_key` | 문자열 | 파이가 사람마다 매기는 키(예: `"1764900000:17"` = 서버 켠 시각:사람 번호). **같은 사람의 camera 이벤트와 final 이벤트가 같은 값**. 정답이 camera 이벤트에 붙어도 final의 행을 찾을 수 있게 |
| `model` | 문자열 / `null` | 판정한 모델 파일 이름(예: `"situation_trees_real.pkl"`). 모델별 성능 비교용 |

```sql
ALTER TABLE events ADD COLUMN IF NOT EXISTS person_key TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS model TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS labeled_at TIMESTAMPTZ;   -- 앱이 정답을 바꿀 때마다 NOW(), 지우면 NULL
CREATE INDEX IF NOT EXISTS idx_events_person_key ON events (device_id, person_key);
```

- `DO UPDATE`에 `person_key = COALESCE(EXCLUDED.person_key, events.person_key)`, `model = EXCLUDED.model`을 더해 주세요.
- `POST /api/events/{id}/label`(앱)에서 `labeled_at`도 함께 바꿔 주세요.

### B2. 파이 → 클라우드: `POST /api/device/events/{edge_event_id}/rows`

- final 이벤트만. 헤더 `X-Device-Key`, `Content-Type: application/gzip`.
- 본문: 파이의 `rows/<날짜>/<id>.json.gz` **파일 그대로**. 풀면 행 객체의 JSON 배열입니다.

```json
[{"session": "실시간", "time_s": 1234.5, "frame_id": 812, "target_id": 17, "radar_id": 3,
  "x": 0.42, "y": 1.35, "status": 2, "n_points": 14,
  "doppler_mean": -0.12, "doppler_abs_mean": 0.31, "doppler_std": 0.22}, ...]
```

  - `doppler_*`는 `NaN`이 들어 있을 수 있습니다(파이썬 `json`이 쓰는 비표준 `NaN`). **클라우드는 풀거나 해석하지 말고 바이트 그대로** 저장해 주세요.
- 크기: 보통 수십 KB, **최대 5MB**(넘으면 `413`).
- 이벤트가 먼저 와야 합니다(없으면 `404`). 같은 사람이 다시 나타나 final이 갱신되면 **같은 id로 다시 옵니다 → 덮어쓰기**.

```sql
CREATE TABLE IF NOT EXISTS event_rows (
    event_id BIGINT PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
    data BYTEA NOT NULL,           -- gzip 그대로
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

- 크기가 작아서 PostgreSQL에 두어도 됩니다(하루 수십 건 × 수십 KB).
- 보관: **정답이 붙은 사람**(그 `person_key`의 camera·final 중 하나라도 `label`이 있음)의 행은 **지우지 말아 주세요**. 나머지는 30일 지나면 지워도 됩니다.

### B3. 내보내기 (저희가 손으로 부름): `GET /api/admin/training/export`

- 인증: 헤더 `X-Admin-Key: <Render 환경변수 RAD2_ADMIN_KEY>`. 틀리면 `401`, 환경변수가 없으면 `503`.
- 쿼리(선택): `since`, `until`(ISO 8601, `labeled_at` 기준), 없으면 전부.
- 응답: `application/zip`

```
manifest.json         {"exported_at", "since", "until", "count", "missing_rows": [<person_key>, ...]}
labels.jsonl          사람 한 명당 한 줄 (아래)
rows/<final 클라우드 id>.json.gz   B2에서 받은 파일 그대로
```

`labels.jsonl` 한 줄:

```json
{"final_id": 812, "edge_event_id": 101, "person_key": "1764900000:17",
 "label": "배달", "label_event_id": 811, "labeled_at": "2026-12-05T10:20:00+00:00",
 "situation": "배회", "prob": 0.87, "model": "situation_trees_real.pkl",
 "started_at": "...", "ended_at": "...", "rows": "rows/812.json.gz"}
```

묶는 규칙:

1. `label`이 있는 이벤트를 모은다(camera든 final이든).
2. `(device_id, person_key)`가 같은 **final** 이벤트를 찾아 그 행(`event_rows`)을 쓴다.
3. 한 사람에게 정답이 둘 이상이면(camera와 final에 따로 표시) `labeled_at`이 가장 늦은 것을 쓴다.
4. final이나 행이 없으면 줄을 빼고 `manifest.missing_rows`에 `person_key`를 적는다.
5. `person_key`가 없는 예전 이벤트는 final 자신에 붙은 정답만 쓴다.
6. 정답이 없는 이벤트는 넣지 않는다(안 본 것이지 "맞음"이 아님).

API 대신 `DATABASE_URL`로 붙는 스크립트(`scripts/export_training.py --out dataset.zip`)로 만들어 주셔도 됩니다. **zip 형식만 위와 같으면** 됩니다.

### B4. 저희 쪽 (참고, 클라우드 할 일 아님)

1. zip을 받아 `rows/*.json.gz` → `<id>_tracks_raw.csv`, `labels.jsonl` → `labels.csv`(`file,situation,split,decide_s,target_id,session`)로 바꿈
2. 기존 녹화와 합쳐 `train_situation.py`로 학습, 고정 테스트 세트로 지금 모델과 비교
3. 나아지면 `deploy.ps1`로 파이에 올림. 앱 기기 상태 화면의 모델 이름으로 확인

---

## 정리: 클라우드 할 일 목록

| 순서 | 할 일 | 크기 |
|---|---|---|
| 1 | B1 `events`에 `person_key`, `model`, `labeled_at` 칸, 저장·갱신 | 작음 |
| 2 | B2 `event_rows` 테이블, `POST .../rows` | 작음 |
| 3 | B3 내보내기 API(또는 스크립트), `RAD2_ADMIN_KEY` | 중간 |
| 4 | A5 R2(또는 다른 저장소) 준비, 환경변수 | 작음 |
| 5 | A1 `POST .../video`, `events.video*` 칸, 저장 뒤 `/ws/live`로 event 다시 보내기 | 중간 |
| 6 | A2 `GET /api/events/{id}/video` (서명 URL), A3 이벤트 JSON에 `video`, `video_duration_s` | 작음 |
| 7 | A4 30일 지난 영상 지우기 | 작음 |

## 같이 정할 것

- 영상 보관 기간(기본 30일 제안). 저장소 용량·요금과 함께
- 저장소 선택(R2 추천). 다른 것을 쓰면 A2의 `url`이 Range 요청을 지원하는지만 확인 부탁드립니다
- `RAD2_ADMIN_KEY` 나누는 방법(내보내기는 저희 둘 정도만 부름)
- 파이 DB를 지워 `edge_event_id`가 1부터 다시 시작할 때, 그 기기의 `event_rows`·영상도 같이 지울지(정답 붙은 행은 남기고 싶음. `person_key`에 부팅마다 다른 값이 들어 있어 겹치지 않음)
