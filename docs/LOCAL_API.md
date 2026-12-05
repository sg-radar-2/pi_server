# 도어 레이더 파이 서버 API

Nov 19, 2026 · @릴

## 기본 정보

- **Base URL**: `http://rad2pi.local:8080` (mDNS가 안 되면 파이 IP)
- **WebSocket**: `ws://rad2pi.local:8080/ws/live?token=<토큰>`
- **형식**: 요청·응답 본문은 JSON (UTF-8), 사진만 `image/jpeg`
- **네트워크**: 파이와 폰이 같은 Wi-Fi에 있어야 한다. 평문 HTTP.
- **기기 찾기**: mDNS 서비스 `_doorradar._tcp` (이름 `doorradar`)

## 공통 규칙

**인증**: `/api/info`와 `/api/pair`만 토큰 없이 부른다. 나머지는 모두 토큰이 필요하다.

1. 서버가 켜질 때 6자리 페어링 코드를 로그와 `~/doorradar-data/pair_code.txt`에 남긴다 (`config.toml`의 `pair_code`로 고정 가능).
2. 앱이 `POST /api/pair`에 코드를 보내면 토큰을 돌려준다. 토큰은 DB에 남아서 서버를 다시 켜도 유효하다.
3. REST는 `Authorization: Bearer <토큰>`, WebSocket은 `?token=<토큰>`.
4. 토큰이 없거나 틀리면 REST는 401, WebSocket은 핸드셰이크를 거절한다.

토큰은 폰마다 따로다. 사진을 받아 갔는지(`/api/photos/*`)도 토큰별로 기록한다. 같은 Wi-Fi의 다른 사람이 사진을 가져가지 못하게 하는 최소한의 장치이고, 토큰 폐기 API는 아직 없다.

**값의 형식**

| 항목 | 형식 |
| --- | --- |
| 시각 | ISO 8601, 한국 시간, 밀리초 3자리: `2026-11-19T15:03:10.120+09:00` |
| 위치 | 레이더(문) 기준 미터. x = 좌우, y = 문에서 멀어지는 방향 |
| 확률 | 0\~1 실수, 소수 둘째 자리 |
| 정상 상황 | `통과` `귀가` `외출` `방문` `배달` |
| 이상 상황 | `장시간 체류` `배회` `반복 접근` |
| 판정 전 | `판단 중` (실시간 프레임에만 나오고, 이벤트에는 안 나옴) |
| 사람 id | `T3+7`: 서버가 매긴 등장 번호를 `+`로 잇은 것. 레이더 ID 아님 |

상황 이름은 위 한국어 문자열 그대로 주고받는다. 번역하거나 코드로 바꾸지 않는다.

**오류**: 본문은 항상 `{"error": "<코드>", "message": "<한국어 설명>"}`이다. 앱은 `error`로 분기하고 `message`는 그대로 보여줘도 된다.

| HTTP | error | 언제 |
| --- | --- | --- |
| 400 | `bad_since` | `since`가 ISO 시각이 아님 |
| 400 | `bad_situation` | 정답 표시의 `situation`이 8개 상황 이름 또는 `null`이 아님 (`판단 중` 불가) |
| 400 | `bad_notify` `bad_camera_prob` `bad_camera_hold_s` `unknown_setting` | 설정 값이 범위 밖이거나 모르는 키 |
| 401 | `unauthorized` | 토큰 없음·틀림 |
| 401 | `bad_code` | 페어링 코드가 틀림 |
| 404 | `not_found` | 없는 이벤트 |
| 404 | `no_photo` | 사진이 없는 이벤트, 또는 파이에서 이미 지워짐(30일 지남) |

레이더가 끊겨도 API는 에러를 내지 않는다. 상태는 `/api/status`의 `radar`와 프레임의 `radar`로만 알린다.

## 엔드포인트 목록

REST 12개와 WebSocket 1개다.

| 메서드 | 경로 | 인증 | 용도 |
| --- | --- | --- | --- |
| GET | `/api/info` | 없음 | 기기 이름, 버전, 모델, 측정 영역 (연결 확인용) |
| POST | `/api/pair` | 없음 | 페어링 코드 → 토큰 |
| GET | `/api/status` | 토큰 | 레이더·카메라·판정 상태, 저장 공간 |
| POST | `/api/radar/reconnect` | 토큰 | 레이더 연결을 끊고 바로 다시 붙기 |
| GET | `/api/events` | 토큰 | 이벤트 목록 (최신순) |
| GET | `/api/events/{id}` | 토큰 | 이벤트 상세 (궁적, 나온 행동 포함) |
| GET | `/api/events/{id}/photo` | 토큰 | 사진 JPEG, `?thumb=1`이면 썸네일 |
| POST | `/api/events/{id}/label` | 토큰 | 정답 표시·되돌리기 (`null`) |
| GET | `/api/settings` | 토큰 | 설정 읽기 |
| PUT | `/api/settings` | 토큰 | 설정 바꾸기 (바꿀 키만) |
| GET | `/api/photos/pending` | 토큰 | 이 폰이 아직 안 받은 사진의 이벤트 id |
| POST | `/api/photos/ack` | 토큰 | 받은 사진 알리기 |
| WS | `/ws/live?token=` | 토큰 | 실시간 프레임(초당 5번) + 새 이벤트 |

FastAPI 자동 문서도 켜져 있다: `http://rad2pi.local:8080/docs`.

## 엔드포인트 상세

### GET /api/info

인증 없이 연결 확인에 쓴다. `region`은 모델에 저장된 측정 영역이라, 앱 지도는 이 값으로 그린다.

```json
{"name": "doorradar", "host": "rad2pi.local", "version": "0.1.0",
 "model": "situation_trees_real", "model_version": "v5",
 "region": {"xmin": -2.0, "xmax": 2.0, "ymin": 0.0, "ymax": 3.0, "fov_deg": 135.0}}
```

### POST /api/pair

```json
요청  {"code": "482913"}
응답  {"token": "Qm3x..."}
```

코드가 틀리면 401 `bad_code`. 부를 때마다 새 토큰을 만든다.

### GET /api/status

```json
{"radar": "ok", "radar_host": "192.168.0.20", "radar_error": null, "frame_rate": 10.0,
 "camera": "ok", "camera_backend": "helper",
 "latency_s": 0.12, "judge_error": null, "cpu_temp_c": 52.3, "uptime_s": 3600,
 "storage": {"used_gb": 6.1, "total_gb": 29.0, "photos": 38},
 "pending_photos": 0}
```

| 필드 | 값 |
| --- | --- |
| `radar` | `ok` · `connecting`(연결·찾는 중) · `disconnected` · `stale`(연결은 됐는데 2초 넘게 프레임 없음) |
| `frame_rate` | 최근 5초 동안 받은 프레임/초 |
| `camera` | `ok` · `error`(마지막 촬영 실패) · `none`(카메라 없음) |
| `camera_backend` | `helper`(picamera2) · `rpicam` · `fake` · `none` |
| `latency_s` | 마지막 판정에 걸린 시간(초). 0.5를 넘으면 판정이 밀리는 중 |
| `cpu_temp_c` | 파이 CPU 온도. 읽을 수 없으면 `null` |
| `storage.used_gb` | 파이 SD 카드 전체 사용량 (사진만의 크기가 아님) |
| `pending_photos` | 이 토큰이 아직 안 받은 사진 수 |

### POST /api/radar/reconnect

본문 없음. 연결을 끊고 바로 다시 붙는다. 결과는 기다리지 않고 `{"radar": "connecting"}`을 돌려주므로, 앱은 잠시 뒤 `/api/status`를 다시 읽는다.

### GET /api/events

| 파라미터 | 기본 | 뜻 |
| --- | --- | --- |
| `since` | 없음 | 이 시각보다 `t`가 늦은 것만. 시간대가 없으면 한국 시간으로 봄 |
| `limit` | 50 | 1\~500 |
| `abnormal` | 없음 | `true` 이상만, `false` 정상만 |

응답은 `t` 내림차순 배열이고, 각 항목은 이벤트에서 `track`과 `behaviors`를 뺀 것이다. `since`가 URL에서 `+09:00`의 `+`를 공백으로 바꿔도 서버가 되돌려 읽는다. 그래도 앱은 `%2B`로 인코딩해서 보낸다.

### GET /api/events/{id}

이벤트 하나 전체(데이터 형식의 이벤트). 없으면 404 `not_found`.

### GET /api/events/{id}/photo

`image/jpeg`. 원본은 1920×1080, `?thumb=1`이면 320×180 썸네일(없으면 원본). 적외선 카메라라 밤에는 흑백이고 낮에는 분홍빛이 돈다. 사진이 없거나 30일이 지나 지워졌으면 404 `no_photo`.

### POST /api/events/{id}/label

정답 표시와 정답 표시 **되돌리기**를 모두 처리한다. 요청 본문에는 `situation` 키를 반드시 포함한다.

**정답 표시 요청**

```json
{"situation": "배달"}
```

**정답 표시 되돌리기 요청**

```json
{"situation": null}
```

- 문자열을 보내면 8개 상황 중 하나로 정답을 설정한다 (`판단 중`은 허용하지 않음).
- `null`을 보내면 해당 이벤트의 기존 정답 표시를 지우고 `label`을 `null`로 되돌린다.
- 같은 이벤트에 다시 요청하면 기존 정답을 덮어쓴다.
- **응답은 기존과 동일한 이벤트 요약 JSON**이며, 되돌리기 시 `label`만 `null`로 바뀐다. 별도의 삭제 API는 없다.
- `situation` 키가 없거나 문자열이 허용된 상황 이름이 아니면 HTTP 400 `bad_situation`을 반환한다.

### GET · PUT /api/settings

PUT은 바꿀 키만 보내고, 응답은 바뀐 뒤 전체 설정이다. 서버를 다시 켜도 유지되고, 다음 판정(0.5초 안)부터 적용된다. 키와 범위는 데이터 형식의 설정.

### GET /api/photos/pending · POST /api/photos/ack

```json
GET  응답  {"ids": [103, 107, 108]}
POST 요청  {"ids": [103, 107]}
     응답  {"acked": 41}
```

`pending`은 사진이 있고, 30일 안이고, 이 토큰이 ack하지 않은 이벤트 id를 오래된 것부터 돌려준다. `acked`는 이 토큰이 지금까지 ack한 수다. 같은 id를 두 번 보내도 된다.

## WebSocket /ws/live

`ws://rad2pi.local:8080/ws/live?token=<토큰>`. 서버가 보내기만 하고 앱이 보낼 것은 없다. 메시지는 JSON 텍스트이고 `type`으로 구분한다.

- 연결하자마자 프레임 하나를 바로 보낸다.
- 이후 `frame`은 초당 5번, 사람이 없어도 보낸다(`people: []`). 2초 넘게 안 오면 연결이 끊긴 것으로 봐도 된다.
- `event`는 생길 때마다 바로 보낸다.
- 새 메시지 종류가 생길 수 있으므로 앱은 모르는 `type`을 무시한다.

**frame**

```json
{"type": "frame", "t": "2026-11-19T15:02:31.400+09:00", "radar": "ok",
 "people": [
   {"id": "T3+7", "x": 0.42, "y": 1.35, "hidden": false,
    "situation": "방문", "prob": 0.82, "abnormal": false,
    "still_s": 6.5, "elapsed_s": 14.2}
 ]}
```

| 필드 | 뜻 |
| --- | --- |
| `radar` | `/api/status`의 `radar`와 같은 값 |
| `people[].id` | 사람 id. 판정이 사람을 이어 붙이면 중간에 `T3` → `T3+7`로 바뀔 수 있다 (첫 번호는 안 바뀜) |
| `x`, `y` | 지금 위치(m). 판정은 0.5초마다지만 위치는 마지막 레이더 프레임 값 |
| `hidden` | 레이더가 놓쳤지만 멈춰 있다고 보는 사람. 마지막 위치에 표시 |
| `situation`, `prob` | 진행 중 판정. 나타난 지 1초가 안 돼 아직 판정에 안 들어간 사람은 `판단 중`, 0 |
| `abnormal` | `situation`이 이상 3가지 중 하나면 true |
| `still_s` | 지금 멈춰 있는 시간(초) |
| `elapsed_s` | 처음 잡힌 뒤 지난 시간(초). 판정 창(최근 180초)을 넘으면 더 늘지 않는다 |

**event**

```json
{"type": "event", "event": {"id": 128, "kind": "camera", "person": "T3+7", "situation": "장시간 체류", "prob": 1.0, "abnormal": true, "photo": true, "t": "...", "started_at": "...", "ended_at": null, "label": null}}
```

`event`는 이벤트 요약(`track`, `behaviors` 없음)이다. 자세한 내용은 `/api/events/{id}`로 받는다. 같은 `id`가 다시 올 수 있다(동작 규칙의 최종 판정 갱신).

**끊겼을 때 (앱)**: 1, 2, 4, 8초(이후 8초 반복) 간격으로 다시 붙는다. 붙으면 마지막으로 받은 이벤트의 `t` 이후를 `/api/events?since=`로 채우고, 사진 동기화를 돌린다. 서버는 끊긴 동안의 메시지를 모아 두지 않는다.

## 데이터 형식

### 이벤트

이벤트는 두 종류다. `camera`는 진행 중 이상 상황으로 촬영한 순간, `final`은 사람이 사라진 뒤의 최종 판정이다. 한 사람에게 `camera`는 이상 상황마다 한 번씩, `final`은 하나만 생긴다.

```json
{
  "id": 128,
  "kind": "final",
  "person": "T3+7",
  "t": "2026-11-19T15:03:40.200+09:00",
  "started_at": "2026-11-19T15:02:17.000+09:00",
  "ended_at": "2026-11-19T15:03:40.200+09:00",
  "situation": "장시간 체류",
  "prob": 1.0,
  "abnormal": true,
  "also": [],
  "end_situation": "방문",
  "behaviors": [
    {"situation": "장시간 체류", "prob": 1.0, "source": "progress"},
    {"situation": "방문", "prob": 0.94, "source": "end"}
  ],
  "reason": "이상 행동 우선: 진행 중 장시간 체류 100% (15.2초부터 1.0초 넘게) → 끝날 때 판정 방문 94% 대신",
  "path": "외곽에서 들어옴(2.4m) → 문으로 사라짐(0.5m)",
  "photo": true,
  "label": null,
  "track": [[0.0, 1.71, 1.66], [0.2, 1.65, 1.61]]
}
```

| 필드 | camera | final | 뜻 |
| --- | --- | --- | --- |
| `id` | ● | ● | 정수. 늘어나기만 하고 재사용 안 함 |
| `kind` | ● | ● | `camera` · `final` |
| `person` | ● | ● | 사람 id (프레임의 `id`와 같은 형식) |
| `t` | ● | ● | 이벤트 시각. camera는 촬영 기준 시각, final은 `ended_at`. 정렬과 `since` 기준 |
| `started_at` | ● | ● | 처음 잡힌 시각 |
| `ended_at` | `null` | ● | 마지막으로 잡힌 시각 |
| `situation`, `prob` | ● | ● | camera: 촬영한 이상 상황. final: 최종 판정 (이상 행동 1순위, 정상 2순위) |
| `abnormal` | ● | ● | `situation`이 이상 3가지 중 하나 |
| `photo` | ● | ● | 사진 있음. final은 같은 사람의 첫 camera 사진을 같이 가리킨다 |
| `label` | ● | ● | 앱에서 표시한 정답. `POST /api/events/{id}/label`에 `{"situation": null}`을 보내면 `null`로 되돌림 |
| `also` | — | ● | 최종 판정과 같은 확률로 동점인 다른 이상 행동 (보통 빈 배열) |
| `end_situation` | — | ● | 사라진 순간의 판정(최종 판정 트리) |
| `behaviors` | — | ●상세만 | 나온 행동 목록. 이상 먼저, 확률 높은 순. `source`: `progress`(진행 중 1초 넘게 이어짐) · `end`(끝날 때) |
| `reason` | — | ● | 판정 근거 문장 (화면에 그대로 표시용, 빈 문자열 가능) |
| `path` | — | ● | 나타난 곳 → 사라진 곳 한 줄 |
| `track` | — | ●상세만 | `[시작부터 초, x, y]`, 0.2초 간격, 위치는 0.3초 이동평균 |

“상세만”은 `/api/events/{id}`에만 있고 목록과 WebSocket 요약에는 없다는 뜻이다. 앱 모델은 — 표시 필드를 nullable로 둔다.

### 설정

```json
{"notify": ["장시간 체류", "배회", "반복 접근"], "camera_on": true, "camera_prob": 0.6, "camera_hold_s": 1.0,
 "region": {"xmin": -2.0, "xmax": 2.0, "ymin": 0.0, "ymax": 3.0, "fov_deg": 135.0}, "device_keep_days": 30}
```

| 키 | 기본 | 바꿀 수 있는 값 | 뜻 |
| --- | --- | --- | --- |
| `notify` | 이상 3가지 전부 | 이상 3가지의 부분 집합 | 앱이 알림을 띄울 상황. 서버는 저장만 하고 알림 판단은 앱이 한다 |
| `camera_on` | true | true/false | 끄면 camera 이벤트는 생기지만 사진이 없다 (`photo: false`) |
| `camera_prob` | 0.6 | 0\~1 | 이상 상황 확률이 이 이상이고 |
| `camera_hold_s` | 1.0 | 0\~10초 | 이 시간 이상 이어지면 촬영 |
| `region` | 모델 값 | 읽기 전용 | 측정 영역 (보내도 무시) |
| `device_keep_days` | 30 | 읽기 전용 | 파이가 사진·이벤트를 두는 기간 (`config.toml`에서만 바뀜) |

휴대폰 사진 보관 기간(기본 300일, 7\~730일)은 폰마다 다를 수 있어 서버 설정에 없다.

## 동작 규칙

### 판정과 이벤트가 생기는 때

&#91;embedded content: 사람 한 명의 이벤트 흐름\]

진행 중에는 frame만 나가고, 이상 상황이 이어지면 camera가, 사라지고 3초가 지나면 final이 나간다.

- **frame**: 사람이 잡히는 동안 초당 5번. 진행 중 판정은 0.5초마다 바뀐다.
- **camera**: 이상 상황 확률이 `camera_prob` 이상으로 `camera_hold_s` 넘게 이어지면 바로. 같은 사람·같은 상황은 한 번만. 사라진 순간에야 이상으로 판정되는 경우(짧게 오간 반복 접근)는 그때.
- **final**: 사람이 사라지고 3초 뒤. 멈춘 채 레이더가 놓친 사람은 사라진 것이 아니라 frame에 `hidden: true`로 남고, 최대 180초 뒤에 final이 나온다.
- **final 갱신**: final이 나간 뒤 같은 사람으로 다시 이어지면(외곽으로 나갔다 30초 안에 가까이서 다시 들어옴 등) 다시 사라질 때 **같은 id의 final**이 내용이 바뀌어 다시 온다. `started_at`과 `label`은 처음 값을 유지한다. 받는 쪽은 id 기준으로 덮어쓴다.
- **사람 id**: 이어 붙으면 `T3` → `T3+7`처럼 길어지고 첫 번호는 그대로다. 서버를 다시 켜면 번호는 1부터 다시 센다.

### 사진 동기화 (폰이 장기 보관)

앱은 켤 때, WebSocket이 다시 붙을 때, 새 `camera` 이벤트가 올 때 아래를 한다.

1. `GET /api/photos/pending` → id 목록
2. id마다 `GET /api/events/{id}`(메타)와 `/photo`(원본)를 받아 폰에 저장
3. 저장이 끝난 id만 `POST /api/photos/ack`

서버는 ack와 상관없이 30일 동안 사진을 둔다. 그동안 다른 폰도 같은 사진을 받을 수 있고, 30일 넘게 연결하지 않은 폰은 그 기간 사진을 못 받는다. `final`과 같은 사람의 `camera`는 같은 사진을 가리키지만 pending에는 둘 다 나온다.

### 보관 기간

서버는 이벤트와 사진을 30일(`device_keep_days`) 동안 둔다. 지난 이벤트는 목록·상세에서 사라지고 사진은 404 `no_photo`다. 토큰과 설정은 계속 유지된다. 사진의 장기 보관은 폰이 맡는다.
