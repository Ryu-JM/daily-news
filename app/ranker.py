"""기사 중요도 판단.

LLM이 후보 기사 전체를 보고 점수/한 줄 요약/선정 이유를 매긴다.
- 제공자 선택: GEMINI_API_KEY가 있으면 Gemini(무료 티어), 없고 ANTHROPIC_API_KEY가 있으면 Claude
- 배치 단위로 실패를 격리: 일부 배치가 실패하면 그 기사들만 키워드 점수로 채운다
- 키가 없거나 모든 배치가 실패하면 전부 키워드 가중치로 점수를 매긴다
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

import anthropic
import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from .config import CATEGORIES, has_claude_credentials, has_gemini_credentials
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
        a.scored_by = "keywords"
    return top_per_category(articles, top_n)


def top_per_category(articles: list[Article], top_n: int) -> list[Article]:
    out: list[Article] = []
    for cat in CATEGORIES:
        items = sorted((a for a in articles if a.category == cat), key=lambda a: a.score, reverse=True)
        out.extend(items[:top_n])
    return out


# ---------------------------------------------------------------------------
# LLM 랭킹 (공통)
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """당신은 한국의 IT/보안 실무자를 위한 아침 뉴스 브리핑 편집자입니다.
후보 기사 목록을 보고, 실무자가 오늘 아침 꼭 알아야 할 기사를 고릅니다.

중요도 판단 기준:
- 보안: 실제 악용 중인 취약점, 널리 쓰이는 제품의 치명적 취약점(CVSS 9+), 대규모 유출/침해,
  랜섬웨어·공급망 공격, 국내 기관/기업 관련 사고, 긴급 패치 권고가 가장 중요합니다.
- IT: 업계 판도를 바꾸는 발표, 주요 기업의 인수·규제·대형 장애, 개발자 생태계에 영향이 큰
  릴리스가 중요합니다. 단순 제품 리뷰, 할인 소식, 루머성 기사는 낮게 평가합니다.
- 같은 사건을 다룬 기사가 여러 개면 가장 정보가 많은 하나만 높게 평가하고 나머지는 낮게 줍니다.

각 기사에 대해 0~10 점수(10이 가장 중요), 한국어 제목(title_ko), 한국어 한 줄 요약(80자 이내),
선정/비선정 이유(40자 이내), 핵심 태그 1~3개를 반환하세요.
title_ko: 영문 기사는 제목을 자연스러운 한국어로 번역하고(제품명·회사명·CVE 번호는 원문 유지),
한국어 기사는 원래 제목을 그대로 돌려줍니다. 입력의 모든 기사를 빠짐없이 평가하고,
id는 입력값을 그대로 돌려줍니다."""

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
                    "title_ko": {"type": "string"},
                    "summary": {"type": "string"},
                    "reason": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "score", "title_ko", "summary", "reason", "tags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


class FatalProviderError(RuntimeError):
    """인증 실패처럼 남은 배치를 더 시도해도 소용없는 오류."""


@dataclass
class Provider:
    name: str  # news.json의 method 값 ("gemini" / "claude")
    batch_size: int  # 한 요청에 보낼 기사 수
    rank_batch: Callable[[list[Article]], dict[str, dict]]
    concurrency: int = 1  # 동시에 보낼 배치 수


def _format_batch(articles: list[Article]) -> str:
    lines = [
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
        for a in articles
    ]
    return "후보 기사 (JSON Lines):\n" + "\n".join(lines)


def _parse_items(text: str) -> dict[str, dict]:
    return {item["id"]: item for item in json.loads(text)["items"]}


def rank_with_provider(articles: list[Article], top_n: int, provider: Provider) -> list[Article] | None:
    """LLM으로 랭킹. 한 배치도 성공하지 못하면 None."""
    results: dict[str, dict] = {}
    batches = [articles[i : i + provider.batch_size] for i in range(0, len(articles), provider.batch_size)]
    with ThreadPoolExecutor(max_workers=provider.concurrency) as pool:
        futures = [pool.submit(provider.rank_batch, b) for b in batches]
        for n, fut in enumerate(futures, 1):
            try:
                results.update(fut.result())
            except FatalProviderError as exc:
                log.error("%s: %s", provider.name, exc)
                for f in futures:
                    f.cancel()
                break
            except Exception as exc:  # 배치 하나의 실패는 그 배치만 키워드로 대체
                log.error("%s 배치 %d 실패 (%s): %s", provider.name, n, type(exc).__name__, exc)
    if not results:
        return None

    # 실패/누락 기사 재시도: 일시적 과부하가 대부분이라 한 번 더 보내면 대개 성공한다.
    # 화면에 오를 가능성이 큰(키워드 점수 높은) 기사부터 한 배치만 다시 보낸다
    retry = [a for a in articles if a.id not in results]
    if retry:
        retry = sorted(retry, key=lambda a: keyword_score(a)[0], reverse=True)[: provider.batch_size]
        try:
            got = provider.rank_batch(retry)
            results.update(got)
            log.info("%s 재시도: %d건 중 %d건 평가", provider.name, len(retry), len(got.keys() & {a.id for a in retry}))
        except Exception as exc:  # noqa: BLE001 - 재시도 실패 시 키워드 점수 유지
            log.warning("%s 재시도 실패 (%s): %s", provider.name, type(exc).__name__, exc)

    missing = 0
    for a in articles:
        item = results.get(a.id)
        if item:
            a.score = float(item["score"])
            a.summary = item["summary"]
            if a.lang == "en":
                a.title_ko = (item.get("title_ko") or "").strip()
            a.reason = item["reason"]
            a.tags = list(item["tags"])[:3]
            a.scored_by = provider.name
        else:  # 모델이 빠뜨렸거나 실패한 배치의 기사는 키워드 점수로 채운다
            missing += 1
            a.score, a.tags = keyword_score(a)
            a.summary = a.snippet[:160]
            a.reason = "키워드 기반 점수"
            a.scored_by = "keywords"
    log.info("%s 랭킹: %d건 평가, %d건 키워드 대체", provider.name, len(articles) - missing, missing)
    return top_per_category(articles, top_n)


# ---------------------------------------------------------------------------
# Gemini (무료 티어)
# ---------------------------------------------------------------------------
GEMINI_TIMEOUT_MS = 120_000
MIN_COVERAGE = 0.8  # 배치 기사 중 이 비율 이상 평가해야 성공으로 인정
GEMINI_TOTAL_BUDGET_S = 300  # 폰 새로고침 대기(8분) 안에 끝나도록
_FLASH_RE = re.compile(r"^gemini-(\d+(?:\.\d+)?)-flash(-lite)?$")


def _resolve_gemini_models(client, preferred: list[str]) -> list[str]:
    """설정된 모델 중 실제로 있는 것 + 자동 탐지한 최신 정식 Flash 모델 순서로 후보를 만든다.

    Gemini 모델 이름은 자주 바뀌므로 ListModels로 확인한다. 목록 조회가 실패하면 설정값을 그대로 쓴다.
    """
    try:
        available = {
            m.name.removeprefix("models/")
            for m in client.models.list()
            if m.name and "generateContent" in (m.supported_actions or [])
        }
    except Exception as exc:  # noqa: BLE001 - 목록 조회 실패 시 설정값으로 진행
        log.warning("Gemini 모델 목록 조회 실패 (%s), 설정된 모델로 진행", exc)
        return list(preferred)

    def flash_order(name: str):
        mt = _FLASH_RE.match(name)
        # Flash-Lite 먼저(빠르고 무료 일일 한도가 큼), 그다음 최신 버전 순
        return (not mt.group(2), -float(mt.group(1)))

    auto = sorted((m for m in available if _FLASH_RE.match(m)), key=flash_order)
    result = [m for m in preferred if m in available]
    result += [m for m in auto if m not in result]
    return result


def _gemini_config(model: str) -> genai_types.GenerateContentConfig:
    # 기사 채점은 깊은 추론이 필요 없다. 생각을 줄여야 응답이 제한 시간 안에 온다
    if model.startswith("gemini-2"):
        thinking = genai_types.ThinkingConfig(thinking_budget=512)
    else:
        thinking = genai_types.ThinkingConfig(thinking_level=genai_types.ThinkingLevel.LOW)
    return genai_types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        response_json_schema=OUTPUT_SCHEMA,
        max_output_tokens=32768,
        thinking_config=thinking,
    )


def gemini_provider(models: list[str]) -> Provider:
    client = genai.Client(
        api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
        # 요청당 시간 제한, SDK 자체 재시도는 끄고 모델 전환으로 대응
        http_options=genai_types.HttpOptions(
            timeout=GEMINI_TIMEOUT_MS, retry_options=genai_types.HttpRetryOptions(attempts=1)
        ),
    )
    state: dict = {}

    lock = threading.Lock()

    def candidates() -> list[str]:
        with lock:
            return list(_init_candidates())

    def _init_candidates() -> list[str]:
        if "models" not in state:
            state["models"] = _resolve_gemini_models(client, models)
            state["deadline"] = time.monotonic() + GEMINI_TOTAL_BUDGET_S
            log.info("Gemini 후보 모델: %s", ", ".join(state["models"]) or "(없음)")
        return state["models"]

    def rank_batch(batch: list[Article]) -> dict[str, dict]:
        # 후보 모델을 순서대로 시도. 없음(404)/한도(429)/과부하(5xx)/시간 초과면 다음 모델로
        last_exc: Exception | None = None
        best: dict[str, dict] | None = None
        for model in candidates():
            if time.monotonic() > state["deadline"]:
                raise RuntimeError(f"Gemini 전체 시간 예산({GEMINI_TOTAL_BUDGET_S}초) 초과")
            started = time.monotonic()
            try:
                resp = client.models.generate_content(
                    model=model, contents=_format_batch(batch), config=_gemini_config(model)
                )
            except genai_errors.ClientError as exc:
                if exc.code in (401, 403) or (exc.code == 400 and "API key" in str(exc)):
                    raise FatalProviderError(f"Gemini 인증 실패 - GEMINI_API_KEY를 확인하세요 ({exc.code})") from exc
                if exc.code not in (404, 429):
                    raise
                last_exc = exc
            except (genai_errors.ServerError, httpx.TimeoutException) as exc:
                last_exc = exc
            else:
                finish = resp.candidates[0].finish_reason if resp.candidates else None
                if not resp.text:
                    raise RuntimeError(f"Gemini 빈 응답 (finish_reason={finish})")
                if finish == genai_types.FinishReason.MAX_TOKENS:
                    raise RuntimeError("Gemini 응답이 max_output_tokens에서 잘렸습니다")
                usage = getattr(resp, "usage_metadata", None)
                log.info(
                    "Gemini %s: %d건 처리 (%.0f초, 토큰 입력 %s / 출력 %s / 생각 %s)",
                    model, len(batch), time.monotonic() - started,
                    getattr(usage, "prompt_token_count", "?"),
                    getattr(usage, "candidates_token_count", "?"),
                    getattr(usage, "thoughts_token_count", "?"),
                )
                items = _parse_items(resp.text)
                covered = len(items.keys() & {a.id for a in batch})
                if covered >= len(batch) * MIN_COVERAGE:
                    return items
                # 가벼운 모델은 기사를 빠뜨리기도 한다. 다른 모델로 다시 시도하되 결과는 보관
                if best is None or len(items) > len(best):
                    best = items
                last_exc = RuntimeError(f"응답 누락 ({covered}/{len(batch)}건만 평가)")
            code = getattr(last_exc, "code", None) or str(last_exc)
            log.warning("Gemini %s 실패 (%s, %.0f초), 다음 모델 시도", model, code, time.monotonic() - started)
            # 없는 모델은 제외, 일시 실패한 모델은 다음 배치에서 뒤로 미룬다
            with lock:  # 배치가 병렬로 돌므로 후보 목록 수정은 잠금 안에서
                if model in state["models"]:
                    state["models"].remove(model)
                    if code != 404:
                        state["models"].append(model)
        if best:
            return best
        raise RuntimeError(f"사용 가능한 Gemini 모델 없음: {last_exc}")

    return Provider(name="gemini", batch_size=25, rank_batch=rank_batch, concurrency=3)


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------
def claude_provider(model: str) -> Provider:
    client = anthropic.Anthropic()

    def rank_batch(batch: list[Article]) -> dict[str, dict]:
        try:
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
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise FatalProviderError("Claude 인증 실패 - ANTHROPIC_API_KEY를 확인하세요") from exc
        if response.stop_reason == "refusal":
            raise RuntimeError(f"Claude가 요청을 거절했습니다: {response.stop_details}")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("응답이 max_tokens에서 잘렸습니다")
        text = next(b.text for b in response.content if b.type == "text")
        return _parse_items(text)

    return Provider(name="claude", batch_size=60, rank_batch=rank_batch)


# ---------------------------------------------------------------------------
# 진입점
# ---------------------------------------------------------------------------
def select_provider(claude_model: str, gemini_models: list[str]) -> Provider | None:
    if has_gemini_credentials():
        return gemini_provider(gemini_models)
    if has_claude_credentials():
        return claude_provider(claude_model)
    return None


def rank(
    articles: list[Article], top_n: int, claude_model: str, gemini_models: list[str]
) -> tuple[list[Article], str]:
    """(선별된 기사, 사용한 방식) 반환."""
    if not articles:
        return [], "none"
    provider = select_provider(claude_model, gemini_models)
    if provider:
        ranked = rank_with_provider(articles, top_n, provider)
        if ranked is not None:
            return ranked, provider.name
        log.error("%s 랭킹 전체 실패. 키워드 방식으로 대체합니다.", provider.name)
    return rank_with_keywords(articles, top_n), "keywords"
