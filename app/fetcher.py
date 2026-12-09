"""RSS/Atom 피드를 병렬로 가져와 정규화된 기사 목록으로 만든다."""
from __future__ import annotations

import calendar
import hashlib
import html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

import feedparser
import httpx

from .config import Feed

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; DailyNewsDigest/1.0)"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


_HANGUL = re.compile(r"[가-힣]")


@dataclass
class Article:
    id: str
    title: str
    url: str
    source: str
    category: str
    published: str | None  # ISO 8601 (UTC)
    snippet: str
    score: float = 0.0
    summary: str = ""
    reason: str = ""
    tags: list[str] = field(default_factory=list)
    title_ko: str = ""  # 영문 기사의 한국어 번역 제목 (LLM 선별 시에만 채워짐)
    lang: str = ""  # "ko" / "en" - 제목에 한글이 있으면 ko
    scored_by: str = ""  # 점수를 매긴 방식: "gemini" / "claude" / "keywords" (나중에 재평가 대상 판별용)
    duplicate_of: str = ""  # 같은 사건의 대표 기사 id (이 기사는 목록에서 숨김)
    related: list[dict] = field(default_factory=list)  # 대표 기사에 묶인 같은 사건 기사 {title, source, url}

    def __post_init__(self) -> None:
        if not self.lang:
            self.lang = "ko" if _HANGUL.search(self.title) else "en"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class FetchResult:
    articles: list[Article]
    errors: dict[str, str]


def clean_text(raw: str | None, limit: int = 400) -> str:
    if not raw:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", raw))
    text = _WS_RE.sub(" ", text).strip()
    return text[:limit]


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    # utm_* 같은 추적 파라미터는 중복 판단에서 제외
    query = "&".join(
        p for p in parts.query.split("&") if p and not p.lower().startswith("utm_")
    )
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), query, ""))


def _published(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        value = entry.get(key)
        if value:
            return datetime.fromtimestamp(calendar.timegm(value), tz=timezone.utc)
    return None


def parse_feed(content: bytes, feed: Feed) -> list[Article]:
    parsed = feedparser.parse(content)
    articles: list[Article] = []
    for entry in parsed.entries:
        link = entry.get("link")
        title = clean_text(entry.get("title"), 300)
        if not link or not title:
            continue
        published = _published(entry)
        url = normalize_url(link)
        articles.append(
            Article(
                id=hashlib.sha1(url.encode()).hexdigest()[:12],
                title=title,
                url=link,
                source=feed.name,
                category=feed.category,
                published=published.isoformat() if published else None,
                snippet=clean_text(entry.get("summary") or entry.get("description")),
            )
        )
    return articles


def _fetch_one(client: httpx.Client, feed: Feed) -> tuple[Feed, list[Article] | None, str | None]:
    try:
        resp = client.get(feed.url)
        resp.raise_for_status()
        return feed, parse_feed(resp.content, feed), None
    except Exception as exc:  # 피드 하나가 실패해도 전체 수집은 계속한다
        log.warning("피드 수집 실패 %s: %s", feed.name, exc)
        return feed, None, str(exc)


def dedupe(articles: list[Article]) -> list[Article]:
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    result: list[Article] = []
    for a in articles:
        url_key = normalize_url(a.url)
        title_key = re.sub(r"\W+", "", a.title.lower())
        if url_key in seen_urls or title_key in seen_titles:
            continue
        seen_urls.add(url_key)
        seen_titles.add(title_key)
        result.append(a)
    return result


def filter_recent(articles: list[Article], lookback_hours: int, now: datetime | None = None) -> list[Article]:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=lookback_hours)
    recent = []
    for a in articles:
        if a.published is None or datetime.fromisoformat(a.published) >= cutoff:
            recent.append(a)
    return recent


def fetch_all(feeds: list[Feed], lookback_hours: int) -> FetchResult:
    errors: dict[str, str] = {}
    collected: list[Article] = []
    with httpx.Client(
        timeout=15.0, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    ) as client, ThreadPoolExecutor(max_workers=8) as pool:
        for feed, articles, error in pool.map(lambda f: _fetch_one(client, f), feeds):
            if error:
                errors[feed.name] = error
            else:
                collected.extend(articles or [])
    return FetchResult(articles=dedupe(filter_recent(collected, lookback_hours)), errors=errors)
