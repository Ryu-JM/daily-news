"""환경 변수와 피드 목록을 한 곳에서 읽는다."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

CATEGORIES = ("it", "security")
# 앞에서부터 시도. "-latest" 별칭은 Google이 최신 Flash 모델로 자동 연결한다
DEFAULT_GEMINI_MODELS = "gemini-flash-latest,gemini-flash-lite-latest"


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    category: str


@dataclass(frozen=True)
class Settings:
    daily_hour: int
    daily_minute: int
    timezone: str
    lookback_hours: int
    top_n: int
    model: str
    gemini_models: list[str]
    port: int
    host: str
    data_file: Path
    feeds_file: Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def load_settings() -> Settings:
    return Settings(
        daily_hour=_int("DAILY_FETCH_HOUR", 8),
        daily_minute=_int("DAILY_FETCH_MINUTE", 0),
        timezone=os.getenv("TIMEZONE", "Asia/Seoul"),
        lookback_hours=_int("LOOKBACK_HOURS", 36),
        top_n=_int("TOP_N_PER_CATEGORY", 12),
        model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5"),
        gemini_models=[m.strip() for m in (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODELS).split(",") if m.strip()],
        port=_int("PORT", 8000),
        host=os.getenv("HOST", "127.0.0.1"),
        data_file=ROOT / "data" / "news.json",
        feeds_file=ROOT / "feeds.json",
    )


def load_feeds(path: Path) -> list[Feed]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    feeds: list[Feed] = []
    for category in CATEGORIES:
        for entry in raw.get(category, []):
            feeds.append(Feed(name=entry["name"], url=entry["url"], category=category))
    return feeds


def has_gemini_credentials() -> bool:
    return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))


def has_claude_credentials() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))
