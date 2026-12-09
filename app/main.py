"""웹 서버 + 매일 아침 자동 수집 스케줄러.

실행: python -m app.main  (또는 run.bat)
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import uvicorn
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import ROOT, has_claude_credentials, has_gemini_credentials, load_settings
from .service import NewsService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("news")

settings = load_settings()
service = NewsService(settings)
scheduler = BackgroundScheduler(timezone=ZoneInfo(settings.timezone))


def _is_stale() -> bool:
    """오늘 아침 예약 시각 이후에 수집한 적이 없으면 True (PC가 꺼져 있었던 경우 보완)."""
    data = service.load()
    if not data:
        return True
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)
    today_run = now.replace(hour=settings.daily_hour, minute=settings.daily_minute, second=0, microsecond=0)
    last = datetime.fromisoformat(data["fetched_at"]).astimezone(tz)
    return now >= today_run and last < today_run


@asynccontextmanager
async def lifespan(_: FastAPI):
    scheduler.add_job(
        service.refresh,
        CronTrigger(hour=settings.daily_hour, minute=settings.daily_minute),
        id="daily-fetch",
        misfire_grace_time=3600,
        coalesce=True,
    )
    scheduler.start()
    log.info("매일 %02d:%02d (%s)에 자동 수집", settings.daily_hour, settings.daily_minute, settings.timezone)
    if not (has_gemini_credentials() or has_claude_credentials()):
        log.warning("LLM API 키(GEMINI_API_KEY / ANTHROPIC_API_KEY)가 없어 키워드 기반 점수로 동작합니다.")
    if _is_stale():
        service.refresh_in_background()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="Daily IT & Security News", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


# PWA: 서비스 워커는 루트 경로에서 제공해야 전체 앱 범위를 제어할 수 있다
@app.get("/sw.js")
def service_worker():
    return FileResponse(ROOT / "static" / "sw.js", media_type="application/javascript")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(ROOT / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/api/news")
def get_news():
    data = service.load() or {"fetched_at": None, "articles": [], "method": None, "feed_errors": {}}
    job = scheduler.get_job("daily-fetch")
    return {
        **data,
        "running": service.running,
        "last_error": service.last_error,
        "next_run": job.next_run_time.isoformat() if job and job.next_run_time else None,
    }


@app.post("/api/refresh")
def refresh():
    started = service.refresh_in_background()
    return {"started": started, "running": True}


def main() -> None:
    uvicorn.run(app, host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
