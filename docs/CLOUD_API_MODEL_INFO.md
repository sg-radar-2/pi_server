# 클라우드 추가 요청: `/api/info`에 파이의 모델 정보 쓰기

2026-12-07 · 앱·파이 담당 → 클라우드 담당 · 기준 코드 `rad2-cloud-backend` `main` `ccf7859`

## 왜

앱의 기기 상태 화면 '판정 모델' 칸은 `GET /api/info`의 `model`·`model_version`을 보여 줍니다.
지금 클라우드는 이 값을 코드에 고정해 둡니다(`app_api.py`의 `get_info`: `"situation_trees_real"`, `"v5"`, `"version": "0.1.0"`).
그래서 파이에 새 모델을 올려도 앱에서는 바뀐 것을 확인할 수 없습니다.

## 파이 쪽 (이미 함)

`/ws/device/live`로 보내는 `status` 메시지에 세 키를 더했습니다. 평평한 형식은 그대로입니다.

```json
{"type": "status", "device_id": "rad2pi", "radar": "ok", ...,
 "version": "0.1.0", "model": "situation_trees_real_1207", "model_version": "v5"}
```

| 키 | 뜻 |
|---|---|
| `version` | 파이 서버 버전 |
| `model` | 판정에 쓰는 모델 파일 이름(확장자 뺌). 모델을 바꾸면 이 값이 바뀝니다 |
| `model_version` | 판정 코드의 모델 형식 번호(`v5`). 코드가 바뀔 때만 바뀝니다 |

지금 클라우드는 `STATUS_KEYS`에 없는 키를 버리므로, 파이가 먼저 보내도 깨지지 않습니다.

## 부탁드리는 것

1. `live_api.py`: `status` 메시지의 `version`·`model`·`model_version`을 기기별로 **마지막 값**으로 기억해 주세요.
   - 15초가 지나도 지우지 말아 주세요(파이가 꺼져 있어도 마지막 모델을 보여 주려고).
   - 메모리에만 두어도 됩니다. 클라우드가 다시 켜진 뒤 파이가 처음 붙기 전까지는 아래 고정 값을 씁니다.
2. `app_api.py` `GET /api/info`: 기억한 값이 있으면 그 세 키를 그 값으로 바꿔 주세요. 없으면 지금 고정 값을 그대로 씁니다.
   - 응답 형식·나머지 키(`name`, `host`, `region`)는 그대로입니다.
   - 기기가 `rad2pi` 하나이므로, 지금처럼 인증 없이 `rad2pi`의 값을 써도 됩니다.
3. `GET /api/status`에는 넣지 않아도 됩니다(`STATUS_KEYS`는 그대로).

## 확인 방법

파이를 켠 뒤 15초쯤 지나 `GET /api/info`를 부르면 `"model": "situation_trees_real_1207"`이 나와야 합니다.
앱에서는 설정 → 기기 상태의 '판정 모델' 칸 아래 글자가 `situation_trees_real_1207`로 바뀝니다.

## 참고

이벤트마다 오는 `model`(`POST /api/device/events`, `CLOUD_API_VIDEO_TRAINING.md` B1)은 이미 DB에 저장되고 있습니다.
그 값은 `situation_trees_real_1207.pkl`처럼 확장자가 붙은 파일 이름입니다. `/api/info`의 `model`은 확장자가 없습니다(앱 SPEC 4장 형식).
