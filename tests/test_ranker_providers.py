from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from app import ranker
from app.fetcher import Article
from app.config import DEFAULT_GEMINI_MODELS, load_settings
from tests.test_pipeline import art


def items_for(batch, score=7.0):
    return {a.id: {"id": a.id, "score": score, "summary": f"요약 {a.id}", "reason": "r", "tags": ["t1", "t2", "t3", "t4"]} for a in batch}


def make_articles(n):
    return [art(f"s{i}", f"security {i}") for i in range(n)] + [art(f"i{i}", f"it {i}", cat="it") for i in range(n)]


def test_failed_batch_is_retried_once():
    calls = []

    def rank_batch(batch):
        calls.append(len(batch))
        if len(calls) == 2:
            raise RuntimeError("boom")
        return items_for(batch)

    arts = make_articles(3)  # 6건, 배치 2건씩 → 3배치 중 1개 실패 → 재시도 성공
    ranked = ranker.rank_with_provider(arts, top_n=10, provider=ranker.Provider("gemini", 2, rank_batch))
    assert calls == [2, 2, 2, 2]
    assert not any(a.reason == "키워드 기반 점수" for a in ranked)


def test_partial_batch_failure_falls_back_per_article():
    calls = []

    def rank_batch(batch):
        calls.append(len(batch))
        if len(calls) in (2, 4):  # 두 번째 배치와 재시도 모두 실패
            raise RuntimeError("boom")
        return items_for(batch)

    arts = make_articles(3)
    ranked = ranker.rank_with_provider(arts, top_n=10, provider=ranker.Provider("gemini", 2, rank_batch))
    assert calls == [2, 2, 2, 2]
    llm = [a for a in ranked if a.summary.startswith("요약")]
    assert len(llm) == 4
    assert all(len(a.tags) <= 3 for a in ranked)
    assert sum(a.reason == "키워드 기반 점수" for a in ranked) == 2


def test_fatal_error_stops_and_returns_none():
    calls = []

    def rank_batch(batch):
        calls.append(1)
        raise ranker.FatalProviderError("bad key")

    assert ranker.rank_with_provider(make_articles(3), 10, ranker.Provider("gemini", 2, rank_batch)) is None
    assert len(calls) == 1


def test_rank_uses_keywords_without_keys(monkeypatch):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    _, method = ranker.rank(make_articles(2), 5, "claude-opus-5-5", ["m"])
    assert method == "keywords"


def test_gemini_preferred_over_claude(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    assert ranker.select_provider("claude-opus-5-5", ["m"]).name == "gemini"


def test_empty_gemini_model_env_uses_default(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "")  # Actions에서 vars 미설정 시 빈 문자열
    assert load_settings().gemini_models == DEFAULT_GEMINI_MODELS.split(",")


class FakeModels:
    def __init__(self, behaviours):
        self.behaviours = behaviours
        self.tried = []

    def generate_content(self, model, contents, config):
        self.tried.append(model)
        b = self.behaviours[model]
        if isinstance(b, int):
            raise genai_errors.ClientError(b, {"error": {"code": b, "message": "x", "status": "X"}})
        return b


def fake_response(text, finish=genai_types.FinishReason.STOP):
    return SimpleNamespace(text=text, candidates=[SimpleNamespace(finish_reason=finish)])


def patch_client(monkeypatch, behaviours):
    models = FakeModels(behaviours)
    monkeypatch.setattr(ranker.genai, "Client", lambda api_key=None, **kw: SimpleNamespace(models=models))
    return models


def test_gemini_falls_through_to_next_model_on_quota(monkeypatch):
    batch = make_articles(1)
    payload = '{"items": [%s]}' % ",".join(
        '{"id": "%s", "score": 5, "summary": "s", "reason": "r", "tags": []}' % a.id for a in batch
    )
    models = patch_client(monkeypatch, {"a": 429, "b": fake_response(payload)})
    result = ranker.gemini_provider(["a", "b"]).rank_batch(batch)
    assert models.tried == ["a", "b"]
    assert set(result) == {a.id for a in batch}


def test_gemini_auth_error_is_fatal(monkeypatch):
    patch_client(monkeypatch, {"a": 403})
    with pytest.raises(ranker.FatalProviderError):
        ranker.gemini_provider(["a"]).rank_batch(make_articles(1))


def test_gemini_truncated_response_raises(monkeypatch):
    patch_client(monkeypatch, {"a": fake_response('{"items": []}', genai_types.FinishReason.MAX_TOKENS)})
    with pytest.raises(RuntimeError):
        ranker.gemini_provider(["a"]).rank_batch(make_articles(1))


def test_gemini_auto_discovers_flash_models(monkeypatch):
    batch = make_articles(1)
    payload = '{"items": [%s]}' % ",".join(
        '{"id": "%s", "score": 5, "summary": "s", "reason": "r", "tags": []}' % a.id for a in batch
    )
    models = patch_client(monkeypatch, {
        "gemini-3.0-flash-lite": 429,
        "gemini-3.0-flash": fake_response(payload),
    })
    listed = ["gemini-2.5-flash", "gemini-3.0-flash-lite", "gemini-3.0-flash", "gemini-3.0-pro",
              "gemini-3.0-flash-preview-09", "text-embedding-004"]
    models.list = lambda: [
        SimpleNamespace(name=f"models/{n}",
                        supported_actions=["embedContent"] if "embedding" in n else ["generateContent"])
        for n in listed
    ]
    provider = ranker.gemini_provider(["gemini-flash-latest"])  # 존재하지 않는 설정 모델
    result = provider.rank_batch(batch)
    assert models.tried == ["gemini-3.0-flash-lite", "gemini-3.0-flash"]  # Lite 먼저
    assert set(result) == {a.id for a in batch}


def test_gemini_server_error_falls_through_and_demotes(monkeypatch):
    batch = make_articles(1)
    payload = '{"items": [%s]}' % ",".join(
        '{"id": "%s", "score": 5, "summary": "s", "reason": "r", "tags": []}' % a.id for a in batch
    )
    models = patch_client(monkeypatch, {"a": 0, "b": fake_response(payload)})

    def generate_content(model, contents, config):
        models.tried.append(model)
        if model == "a":
            raise genai_errors.ServerError(503, {"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}})
        return fake_response(payload)

    models.generate_content = generate_content
    provider = ranker.gemini_provider(["a", "b"])
    provider.rank_batch(batch)
    provider.rank_batch(batch)
    assert models.tried == ["a", "b", "b"]  # 두 번째 배치는 과부하였던 a를 뒤로 미룸


def test_english_articles_get_korean_title(monkeypatch):
    en = Article(id="en1", title="Chrome zero-day exploited", url="https://a/1", source="s",
                 category="security", published=None, snippet="")
    ko = Article(id="ko1", title="크롬 제로데이 악용", url="https://a/2", source="s",
                 category="security", published=None, snippet="")
    assert (en.lang, ko.lang) == ("en", "ko")

    def rank_batch(batch):
        return {a.id: {"id": a.id, "score": 9, "title_ko": "번역 제목", "summary": "요약", "reason": "r", "tags": []}
                for a in batch}

    ranker.rank_with_provider([en, ko], 10, ranker.Provider("gemini", 10, rank_batch))
    assert en.title_ko == "번역 제목"
    assert ko.title_ko == ""  # 한국어 기사는 원래 제목 그대로 사용


def test_gemini_incomplete_response_tries_next_model(monkeypatch):
    batch = make_articles(5)  # 10건
    def payload(arts):
        return '{"items": [%s]}' % ",".join(
            '{"id": "%s", "score": 5, "summary": "s", "reason": "r", "tags": []}' % a.id for a in arts)
    models = patch_client(monkeypatch, {"a": fake_response(payload(batch[:3])), "b": fake_response(payload(batch))})
    result = ranker.gemini_provider(["a", "b"]).rank_batch(batch)
    assert models.tried == ["a", "b"]
    assert len(result) == 10


def test_gemini_keeps_partial_result_when_all_models_incomplete(monkeypatch):
    batch = make_articles(5)
    partial = '{"items": [{"id": "%s", "score": 5, "summary": "s", "reason": "r", "tags": []}]}' % batch[0].id
    patch_client(monkeypatch, {"a": fake_response(partial)})
    assert list(ranker.gemini_provider(["a"]).rank_batch(batch)) == [batch[0].id]


def test_gemini_dedupe_returns_groups(monkeypatch):
    pool = make_articles(1)
    groups = '{"groups": [{"keep": "%s", "duplicates": ["%s"]}]}' % (pool[0].id, pool[1].id)
    models = patch_client(monkeypatch, {"a": 503, "b": fake_response(groups)})

    def generate_content(model, contents, config):
        models.tried.append(model)
        if model == "a":
            raise genai_errors.ServerError(503, {"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}})
        assert config.system_instruction == ranker.DEDUPE_PROMPT
        return fake_response(groups)

    models.generate_content = generate_content
    assert ranker.gemini_provider(["a", "b"]).dedupe(pool) == [{"keep": pool[0].id, "duplicates": [pool[1].id]}]
    assert models.tried == ["a", "b"]
