"""서버 없이 배포하기 위한 정적 사이트 빌드 (GitHub Actions에서 실행).

뉴스를 한 번 수집·선별한 뒤 static/ 파일과 news.json을 site/ 폴더에 모은다.
실행: python -m app.build_static [--skip-fetch]
환경 변수 GITHUB_REPOSITORY(owner/repo)가 있으면 앱의 새로고침 버튼이
이 저장소의 워크플로를 실행하도록 설정한다.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .config import ROOT, load_settings
from .service import NewsService

SITE = ROOT / "site"
WORKFLOW_FILE = "news.yml"


def next_run_iso(settings) -> str:
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)
    run = now.replace(hour=settings.daily_hour, minute=settings.daily_minute, second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    return run.isoformat()


def build(skip_fetch: bool = False) -> None:
    settings = load_settings()
    service = NewsService(settings)
    if not skip_fetch:
        service.refresh()
        if service.last_error:
            raise SystemExit(f"뉴스 수집 실패: {service.last_error}")
    data = service.load()
    if data is None:
        raise SystemExit("data/news.json이 없습니다. --skip-fetch 없이 실행하세요.")

    if SITE.exists():
        shutil.rmtree(SITE)
    shutil.copytree(ROOT / "static", SITE / "static")
    for name in ("sw.js", "manifest.webmanifest"):
        shutil.move(SITE / "static" / name, SITE / name)

    config = {
        "mode": "static",
        "repo": os.getenv("GITHUB_REPOSITORY", ""),
        "workflow": WORKFLOW_FILE,
        "branch": os.getenv("GITHUB_REF_NAME", "main"),
    }
    index = (SITE / "static" / "index.html").read_text(encoding="utf-8")
    index = index.replace(
        'window.NEWS_CONFIG = { mode: "server" };',
        f"window.NEWS_CONFIG = {json.dumps(config)};",
    )
    (SITE / "index.html").write_text(index, encoding="utf-8")
    (SITE / "static" / "index.html").unlink()

    payload = {**data, "running": False, "last_error": None, "next_run": next_run_iso(settings)}
    (SITE / "news.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (SITE / ".nojekyll").write_text("", encoding="utf-8")
    print(f"site/ 빌드 완료: 기사 {len(data['articles'])}건 ({data.get('method')})")


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    build(skip_fetch="--skip-fetch" in sys.argv)
