# Daily IT & Security News

매일 아침 IT/보안 RSS 피드를 수집하고, LLM(기본: Gemini 무료 티어)으로 중요한 기사만 골라 모바일 우선 카드 UI(PWA)로 보여주는 앱.
최종 사용 형태는 **스마트폰 홈 화면에 설치한 PWA**다. UI 변경 시 항상 모바일 폭(~390px)을 먼저 고려할 것.

## 구조
- `app/fetcher.py` — 피드 병렬 수집(httpx + feedparser), HTML 제거, URL/제목 기준 중복 제거, `LOOKBACK_HOURS` 필터
- `app/ranker.py` — LLM 랭킹. `GEMINI_API_KEY` 있으면 Gemini(`google-genai`, `response_json_schema`, `GEMINI_MODEL` 목록을 404/429 시 순차 시도), 없으면 `ANTHROPIC_API_KEY`로 Claude(`client.beta.messages.create` + JSON schema + `fallbacks="default"`). 배치 단위로 실패 격리, 실패 배치·누락 기사는 키워드 점수로 대체. 인증 오류는 `FatalProviderError`로 즉시 중단
- `app/service.py` — 수집→랭킹→`data/news.json` 저장. 락으로 동시 실행 방지
- `app/main.py` — FastAPI + APScheduler(매일 `DAILY_FETCH_HOUR:MINUTE`). 서버 시작 시 오늘 예약 수집을 놓쳤으면 즉시 수집
- `static/` — 바닐라 JS 프론트엔드, `manifest.webmanifest` + `sw.js`(PWA). 관심 뉴스(★)는 기기 localStorage `starred-articles`에 기사 전체를 저장 (서버 없음)
- `feeds.json` — 피드 목록(`it` / `security`). 피드 추가·삭제는 여기서만
- 설정은 `.env` (`.env.example` 참고). 비밀값은 `.env`에만 둔다

## 배포 (서버 없음, 실사용 경로)
- 저장소 `Ryu-JM/daily-news` (공개) → https://ryu-jm.github.io/daily-news/
- `.github/workflows/news.yml`: `workflow_dispatch`(폰 새로고침)는 항상 전체 수집 → 테스트 → `python -m app.build_static` → Pages 배포
- 예약 실행: GitHub cron은 자주 건너뛰거나 몇 시간씩 늦는다(실측). 그래서 07:10/07:40/08:05 KST + 09:20~23:20 매시에 걸어 두고, 모두 `build_static --rescore`로 돈다: 오늘 07:00 KST 이후 수집이 없으면(`is_stale`) 전체 수집, 있으면 `candidates.json`에서 `scored_by == "keywords"`인 기사만 재평가, 할 게 없으면 배포 생략(`changed=false`). 수동 재평가: `gh workflow run news.yml -f rescore=true`
- 앱 보완: 폰에서 열었을 때 오늘 07시 이후 데이터가 없으면 저장된 토큰으로 워크플로를 자동 dispatch (20분에 한 번만)
- `app/build_static.py`가 `site/`에 정적 사이트 생성, `index.html`의 `window.NEWS_CONFIG`를 static 모드로 치환
- static 모드에서 새로고침 버튼은 폰에 저장된 GitHub fine-grained 토큰으로 워크플로를 dispatch하고 `news.json`의 `fetched_at` 변경을 폴링
- LLM 키는 저장소 Secret `GEMINI_API_KEY`(우선) / `ANTHROPIC_API_KEY`. 모델 변경은 저장소 Variable `GEMINI_MODEL`(쉼표 구분). 둘 다 없으면 키워드 폴백
- `.github/workflows/keepalive.yml`: 매달 1일, 마지막 커밋이 40일 넘었으면 빈 커밋 (공개 저장소 60일 무활동 시 예약 실행 자동 중지 방지). 원격에 봇 커밋이 생길 수 있으니 push 전 `git pull --rebase`
- 프론트엔드 경로는 반드시 상대 경로 유지 (Pages는 `/daily-news/` 하위에서 서빙)

## 명령
- 실행: `run.bat` (최초 실행 시 `.venv` 생성 + 의존성 설치) → http://127.0.0.1:8000
- 테스트: `.venv\Scripts\python -m pytest -q`
- 수동 1회 수집(서버 없이): `.venv\Scripts\python -c "from app.config import load_settings; from app.service import NewsService; NewsService(load_settings()).refresh()"`
- 폰에서 접속: `.env`에 `HOST=0.0.0.0` 후 같은 Wi-Fi에서 `http://<PC IP>:8000`

## 규칙
- Gemini 무료 티어는 한도·모델이 자주 바뀐다. 요청 수를 늘리는 변경(배치 축소 등)은 무료 한도를 고려할 것
- Claude 모델 기본값은 `claude-opus-5-5`(`.env`의 `CLAUDE_MODEL`로 변경). Opus 5.5는 `thinking` disabled/`budget_tokens`/`temperature`가 400이므로 넣지 말 것. 깊이는 `output_config.effort`로 조절
- 랭킹이 실패해도 앱은 항상 키워드 폴백으로 결과를 내야 한다. 새 제공자는 `Provider`로 감싸 `rank_with_provider()`를 거치게 할 것
- 피드 하나의 실패가 전체 수집을 막으면 안 된다 (`feed_errors`에 기록만)
- API 응답 형태(`/api/news`)를 바꾸면 `static/app.js`도 함께 수정
- 프론트엔드에 빌드 도구를 도입하지 않는다 (정적 파일 그대로 서빙)
- 코드 변경 후 `pytest` 통과 확인
