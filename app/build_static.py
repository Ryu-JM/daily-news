"""서버 없이 배포하기 위한 정적 사이트 빌드 (GitHub Actions에서 실행).

뉴스를 한 번 수집·선별한 뒤 static/ 파일과 news.json을 site/ 폴더에 모은다.
실행: python -m app.build_static [--skip-fetch | --rescore]
  --rescore: 수집하지 않고, 배포된 사이트의 후보 중 키워드로 채워진 기사만 LLM으로 재평가한다.
             바뀐 게 없으면 사이트를 만들지 않는다 (GITHUB_OUTPUT에 changed=false).
환경 변수 GITHUB_REPOSITORY(owner/repo)가 있으면 앱의 새로고침 버튼이
이 저장소의 워크플로를 실행하도록 설정한다.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from .config import ROOT, load_settings
from .service import NewsService, is_stale

SITE = ROOT / "site"
WORKFLOW_FILE = "news.yml"
log = logging.getLogger(__name__)


def pages_url() -> str:
    if os.getenv("PAGES_URL"):
        return os.environ["PAGES_URL"].rstrip("/") + "/"
    owner, _, repo = os.getenv("GITHUB_REPOSITORY", "").partition("/")
    if not repo:
        raise SystemExit("GITHUB_REPOSITORY 또는 PAGES_URL이 필요합니다")
    return f"https://{owner.lower()}.github.io/{repo}/"


def set_output(name: str, value: str) -> None:
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def download_published(service: NewsService) -> bool:
    """배포된 사이트에서 news.json / candidates.json을 받아 data/에 둔다."""
    base = pages_url()
    stamp = int(datetime.now().timestamp())
    got = {}
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        for name in ("news.json", "candidates.json"):
            res = client.get(f"{base}{name}?t={stamp}")
            if res.status_code != 200:
                log.info("%s%s 없음 (HTTP %s)", base, name, res.status_code)
                return False
            got[name] = res.json()
    news = {k: v for k, v in got["news.json"].items() if k not in ("running", "last_error", "next_run")}
    service._write(service.settings.data_file, news)
    service._write(service.candidates_file, got["candidates.json"])
    return True


def next_run_iso(settings) -> str:
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)
    run = now.replace(hour=settings.daily_hour, minute=settings.daily_minute, second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    return run.isoformat()


def build(skip_fetch: bool = False, rescore: bool = False) -> None:
    settings = load_settings()
    service = NewsService(settings)
    if rescore:
        published = download_published(service)
        if published and is_stale(service.load(), settings):
            # 예약 실행은 모두 --rescore로 돈다. 오늘 아침 수집이 아직 없으면 전체 수집
            # (GitHub가 예약 실행을 자주 건너뛰거나 몇 시간씩 늦추기 때문에 여러 시각에 걸어 둔다)
            log.warning("오늘 아침 수집이 없어 재평가 대신 전체 수집을 합니다")
            rescore = False
    if rescore:
        if not published or service.rescore() == 0:
            print("재평가할 기사가 없거나 바뀐 것이 없어 배포를 건너뜁니다")
            set_output("changed", "false")
            return
    elif not skip_fetch:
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
    candidates = service.load_candidates()
    if candidates is not None:  # 나중에 재평가(--rescore)할 때 다시 받아 쓴다
        (SITE / "candidates.json").write_text(json.dumps(candidates, ensure_ascii=False), encoding="utf-8")
    (SITE / ".nojekyll").write_text("", encoding="utf-8")
    set_output("changed", "true")
    print(f"site/ 빌드 완료: 기사 {len(data['articles'])}건 ({data.get('method')})")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    build(skip_fetch="--skip-fetch" in sys.argv, rescore="--rescore" in sys.argv)
