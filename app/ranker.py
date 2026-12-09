"""기사 중요도 판단.

1순위: Claude API가 후보 기사 전체를 보고 점수/한 줄 요약/선정 이유를 매긴다.
2순위: 자격 증명이 없거나 API 호출이 실패하면 키워드 가중치로 점수를 매긴다.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

import anthropic

from .config import CATEGORIES, has_claude_credentials
from .fetcher import Article

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 키워드 폴백
# ---------------------------------------------------------------------------
KEYWORDS: dict[str, float] = {
    # 보안 - 긴급도 높음
    "zero-day": 5, "0-day": 5, "제로데이": 5, "actively exploited": 5, "in the wild": 4,
    "known exploited": 4, "kev": 3, "rce": 4, "remote code execution": 4, "원격 코드": 4,
    "cve-": 3, "critical": 3, "긴급": 3, "취약점": 3, "vulnerability": 3, "patch": 2, "패치": 2,
    "ransomware": 4, "랜섬웨어": 4, "breach": 4, "data leak": 4, "유출": 4, "해킹": 3,
    "supply chain": 4, "공급망": 4, "backdoor": 4, "백도어": 4, "apt": 3, "malware": 3,
    "악성코드": 3, "phishing": 2, "피싱": 2, "cisa": 2, "kisa": 2, "개인정보": 2,
    # IT - 산업 영향
    "launch": 1, "출시": 1, "release": 1, "acquisition": 3, "acquire": 3, "인수": 3,
    "outage": 3, "장애": 3, "layoff": 2, "regulation": 2, "규제": 2, "antitrust": 2,
    "ai": 1, "llm": 2, "gpu": 1, "반도체": 2, "openai": 2, "anthropic": 2, "claude": 2,
    "google": 1, "microsoft": 1, "apple": 1, "nvidia": 2, "aws": 1, "linux": 1,
}
_CVSS_RE = re.compile(r"cvss[^0-9]{0,10}(9(\.\d)?|10(\.0)?)", re.I)


def keyword_score(article: Article) -> tuple[float, list[str]]:
    text = f"{article.title} {article.snippet}".lower()
    score = 0.0
    hits: list[str] = []
    for kw, weight in KEYWORDS.items():
        if kw in text:
            # 제목에 있으면 가중치를 더 준다
            score += weight * (1.5 if kw in article.title.lower() else 1.0)
            hits.append(kw)
    if _CVSS_RE.search(text):
        score += 4
        hits.append("cvss≥9")
    if article.published:
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(article.published)).total_seconds() / 3600
        score += max(0.0, 2.0 - age_h / 12)  # 최신 기사 보너스 (최대 2점)
    # 0~10 스케일로 압축
    return round(min(10.0, score / 2), 1), hits[:5]


def rank_with_keywords(articles: list[Article], top_n: int) -> list[Article]:
    for a in articles:
        a.score, a.tags = keyword_score(a)
        a.summary = a.snippet[:160]
        a.reason = "키워드: " + ", ".join(a.tags) if a.tags else "최신 기사"
    return _top_per_category(articles, top_n)


def _top_per_category(articles: list[Article], top_n: int) -> list[Article]:
    out: list[Article] = []
    for cat in CATEGORIES:
        items = sorted((a for a in articles if a.category == cat), key=lambda a: a.score, reverse=True)
        out.extend(items[:top_n])
    return out


# ---------------------------------------------------------------------------
# Claude 랭킹
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """당신은 한국의 IT/보안 실무자를 위한 아침 뉴스 브리핑 편집자입니다.
후보 기사 목록을 보고, 실무자가 오늘 아침 꼭 알아야 할 기사를 고릅니다.

중요도 판단 기준:
- 보안: 실제 악용 중인 취약점, 널리 쓰이는 제품의 치명적 취약점(CVSS 9+), 대규모 유출/침해,
  랜섬웨어·공급망 공격, 국내 기관/기업 관련 사고, 긴급 패치 권고가 가장 중요합니다.
- IT: 업계 판도를 바꾸는 발표, 주요 기업의 인수·규제·대형 장애, 개발자 생태계에 영향이 큰
  릴리스가 중요합니다. 단순 제품 리뷰, 할인 소식, 루머성 기사는 낮게 평가합니다.
- 같은 사건을 다룬 기사가 여러 개면 가장 정보가 많은 하나만 높게 평가하고 나머지는 낮게 줍니다.

각 기사에 대해 0~10 점수(10이 가장 중요), 한국어 한 줄 요약(80자 이내),
선정/비선정 이유(40자 이내), 핵심 태그 1~3개를 반환하세요. 입력의 모든 기사를 빠짐없이 평가합니다."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "score": {"type": "number"},
                    "summary": {"type": "string"},
                    "reason": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "score", "summary", "reason", "tags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

# 한 번의 요청에 보낼 최대 기사 수 (출력이 너무 길어지지 않도록 나눠서 보냄)
BATCH_SIZE = 60


def _format_batch(articles: list[Article]) -> str:
    lines = []
    for a in articles:
        lines.append(
            json.dumps(
                {
                    "id": a.id,
                    "category": a.category,
                    "source": a.source,
                    "published": a.published,
                    "title": a.title,
                    "snippet": a.snippet,
                },
                ensure_ascii=False,
            )
        )
    return "후보 기사 (JSON Lines):\n" + "\n".join(lines)


def _rank_batch(client: anthropic.Anthropic, model: str, batch: list[Article]) -> dict[str, dict]:
    response = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SYSTEM_PROMPT,
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
        messages=[{"role": "user", "content": _format_batch(batch)}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"Claude가 요청을 거절했습니다: {response.stop_details}")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("응답이 max_tokens에서 잘렸습니다")
    text = next(b.text for b in response.content if b.type == "text")
    return {item["id"]: item for item in json.loads(text)["items"]}


def rank_with_claude(articles: list[Article], top_n: int, model: str) -> list[Article]:
    client = anthropic.Anthropic()
    results: dict[str, dict] = {}
    for i in range(0, len(articles), BATCH_SIZE):
        results.update(_rank_batch(client, model, articles[i : i + BATCH_SIZE]))
    for a in articles:
        item = results.get(a.id)
        if item:
            a.score = float(item["score"])
            a.summary = item["summary"]
            a.reason = item["reason"]
            a.tags = item["tags"][:3]
        else:  # 모델이 빠뜨린 기사는 키워드 점수로 채운다
            a.score, a.tags = keyword_score(a)
            a.summary = a.snippet[:160]
    return _top_per_category(articles, top_n)


def rank(articles: list[Article], top_n: int, model: str) -> tuple[list[Article], str]:
    """(선별된 기사, 사용한 방식) 반환."""
    if not articles:
        return [], "none"
    if has_claude_credentials():
        try:
            return rank_with_claude(articles, top_n, model), "claude"
        except anthropic.AuthenticationError:
            log.error("Claude 인증 실패 - ANTHROPIC_API_KEY를 확인하세요. 키워드 방식으로 대체합니다.")
        except anthropic.RateLimitError:
            log.error("Claude 요청 한도 초과. 키워드 방식으로 대체합니다.")
        except anthropic.APIStatusError as exc:
            log.error("Claude API 오류 (%s): %s. 키워드 방식으로 대체합니다.", exc.status_code, exc.message)
        except anthropic.APIConnectionError:
            log.error("Claude API 연결 실패. 키워드 방식으로 대체합니다.")
        except (RuntimeError, json.JSONDecodeError, KeyError, StopIteration) as exc:
            log.error("Claude 응답 처리 실패: %s. 키워드 방식으로 대체합니다.", exc)
    return rank_with_keywords(articles, top_n), "keywords"
