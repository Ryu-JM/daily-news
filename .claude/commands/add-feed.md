---
description: feeds.json에 새 RSS 피드를 추가하고 실제로 파싱되는지 검증
argument-hint: <it|security> <이름> <RSS URL 또는 사이트 URL>
---

`feeds.json`에 피드를 추가한다. 인자: $ARGUMENTS

1. 카테고리가 `it` 또는 `security`인지 확인한다. 아니면 사용자에게 묻는다.
2. URL이 RSS/Atom이 아니라 사이트 주소라면 페이지의 `<link rel="alternate" type="application/rss+xml">`를 찾아 피드 URL을 알아낸다.
3. 아래 명령으로 실제 파싱되는지, 기사 몇 건이 나오는지 확인한다:
   `.venv\Scripts\python -c "import httpx; from app.fetcher import parse_feed; from app.config import Feed; r=httpx.get('<URL>', follow_redirects=True, timeout=15, headers={'User-Agent':'Mozilla/5.0'}); print(len(parse_feed(r.content, Feed('t','<URL>','it'))))"`
4. 0건이거나 오류면 추가하지 말고 이유를 보고한다.
5. 성공하면 `feeds.json`의 해당 카테고리 배열에 `{"name", "url"}`을 추가하고, 이미 같은 URL이 있으면 건너뛴다.
