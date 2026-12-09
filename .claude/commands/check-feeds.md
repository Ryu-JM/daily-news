---
description: feeds.json의 모든 피드 상태(성공/실패, 최근 기사 수)를 점검
---

서버를 띄우지 않고 피드만 점검한다:

`.venv\Scripts\python -c "from app.config import load_settings, load_feeds; from app.fetcher import fetch_all; s=load_settings(); r=fetch_all(load_feeds(s.feeds_file), s.lookback_hours); from collections import Counter; print(Counter(a.source for a in r.articles)); print(r.errors)"`

결과를 표로 정리한다: 피드 이름 / 최근 `LOOKBACK_HOURS` 내 기사 수 / 오류.
실패한 피드는 원인(403, 404, 타임아웃, 파싱 실패 등)을 추정하고, URL이 바뀐 것 같으면 대체 URL을 찾아 제안한다. `feeds.json`은 사용자 확인 후에만 수정한다.
