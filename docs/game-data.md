# 다른 도구에서 경기 데이터 읽기

앱이 저장한 자료를 분석 도구에서 읽을 때 쓰는 안내입니다. **읽기만** 하세요. API 키와 앱 설정은 들어 있지 않습니다.

## 1. 경기 목록: `index.json`

위치: `<녹화 저장 위치>\data\index.json` (기본 `내 동영상\LoLRecorder\data\index.json`)

경기 데이터가 들어오거나, 녹화가 정리되거나, 랭크가 기록될 때마다 새로 씁니다. 최근 경기가 먼저 나옵니다.

```json
{"format": 1, "games": [
{"match_id": "KR_1234567890", "account": "이름#태그", "queue_id": 420, "started_at": "2026-12-25T07:40:11", "ready": true,
 "match": "matches/KR_1234567890.json", "timeline": "timelines/KR_1234567890_timeline.json",
 "events": "../2026-12-25_074011_챔피언/events.json", "draft": null,
 "rank_after": {"tier": "EMERALD", "division": "III", "lp": 42}}
]}
```

| 필드 | 뜻 |
|---|---|
| `account` | 그 판을 한 계정. 본캐/부캐는 이 값으로 나눕니다 |
| `started_at` | 이 PC 의 시각 (한국 시간). 녹화한 경기는 녹화를 시작한 시각 |
| `ready` | `true` 면 `match` 와 `timeline` 이 모두 있음. `false` 는 받는 중이거나 받지 못한 판 (연습 모드 등) |
| `match`, `timeline` | Riot Match-v5 원본. `index.json` 이 있는 폴더 기준 위치 (다른 드라이브면 전체 경로) |
| `events` | 녹화 중 모은 이벤트. 녹화하지 않은 판은 `null` |
| `draft` | 밴픽 (0.1.5 부터 녹화한 판). 없으면 `null` |
| `rank_after` | 그 판이 끝난 뒤의 랭크. 0.1.11 부터 쌓이고, 없으면 `null`. 마스터 이상은 `division` 이 `null` |

- 나눠 녹화한 경기도 한 줄입니다 (`events` 는 첫 번째 녹화의 것).
- 파일을 바꿔 쓰는 순간에는 열기에 실패할 수 있으니 잠시 뒤 다시 읽으세요.
- `format` 이 1 이 아니면 형식이 바뀐 것입니다. 필드가 늘어나는 것만으로는 바꾸지 않습니다.

## 2. 내 선택 기록: `activity` 표

위치: `%APPDATA%\LoLRecorder\games.db` (SQLite). 앱이 쓰고 있으므로 읽기 전용으로 여세요.

```python
import json, os, sqlite3
db = os.environ["APPDATA"].replace("\\", "/") + "/LoLRecorder/games.db"
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
picks = [(m, json.loads(d)) for m, d in con.execute("SELECT match_id, data FROM activity WHERE kind = 'pick'")]
```

| 열 | 뜻 |
|---|---|
| `at` | 이 PC 의 시각 (1/1000초까지) |
| `session` | 밴픽/게임 하나를 묶는 값. 게임과 상관없는 클릭은 비어 있음 |
| `match_id` | 녹화가 시작되면 앞선 밴픽 줄에도 채워짐. 닷지했거나 녹화하지 않은 판은 비어 있음 |
| `kind`, `data` | 종류와 내용 (JSON) |

| `kind` | 언제 | `data` |
|---|---|---|
| `draft_start` / `draft_end` | 밴픽 시작 / 끝 | `model`(쓴 승률 모델) / `started`(게임이 시작됐는지) |
| `draft` | 밴픽 상태나 보여준 추천이 바뀔 때마다 | 양 팀 `[챔피언, 포지션, 확정]`, 밴, 그때 화면의 `favorites` · `model_picks` · `current` · `build` |
| `hover` / `pick` | 내가 챔피언을 띄움 / 확정함 | `champion`, 마지막으로 본 후보, 후보 안에서의 순위 `favorite_rank` · `model_rank` (없으면 `null`) |
| `ban` | 내 밴 | `champion` (-1 = 밴 안 함) |
| `build` | 게임 시작 때 고정한 룬/아이템 추천 | `build` |
| `game` / `game_end` | 게임 시작 / 끝 | 내 챔피언, 포지션, 룬, 양 팀 |
| `items` | 내 아이템이 바뀔 때 | `time`(게임 시간, 초), `added`, `removed`, `items`(지금 가진 것) |
| `replay` / `replay_seek` | 데스 리플레이가 나옴 / 재생바로 옮김 | `length` / `to` (초) |
| `click` | 앱 창의 단추를 누름 | `button`, 체크박스면 `checked` |
| `tab`, `open`, `seek` | 탭 이동, 녹화 열기, 영상 위치 이동 | `name` / `match_id`, `video` / `to` |

- 후보의 `model` 은 모델이 예상한 승률(0~1), `wins` · `games` 는 그때까지의 내 전적입니다.
- 챔피언, 아이템, 룬은 Riot 의 번호입니다. 소환사 이름은 적지 않습니다.
- `items` 는 3초마다 비교한 것이라 시각이 몇 초 늦을 수 있습니다. 정확한 구매 기록은 타임라인에 있습니다.
- 앱에서 경기를 "완전히 삭제"하면 그 경기의 기록도 지워집니다.

## 3. 랭크: `ranks` 표

같은 DB 에 있습니다. `match_id`, `riot_id`, `queue_id`, `tier`, `division`, `lp`, `wins`, `losses`, `recorded_at`.
경기가 끝난 뒤 10분 안에 승패가 한 판 늘어난 것을 확인했을 때만 남습니다 (다시하기, 클라이언트를 바로 끈 판은 없음).
