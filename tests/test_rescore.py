import dataclasses

from app import service as service_mod
from app.config import load_settings
from app.ranker import Provider
from app.service import NewsService
from tests.test_pipeline import art


def make_service(tmp_path):
    settings = dataclasses.replace(load_settings(), data_file=tmp_path / "news.json", top_n=2)
    return NewsService(settings)


def seed(svc, articles):
    svc._save(
        {"fetched_at": "2026-12-09T00:00:00+00:00", "method": "gemini", "articles": []},
        candidates=articles,
    )


def test_rescore_only_sends_keyword_scored_articles(tmp_path, monkeypatch):
    svc = make_service(tmp_path)
    done = art("a", "done article")
    done.score, done.scored_by = 3, "gemini"
    pending = art("b", "pending article")
    pending.score, pending.scored_by = 1, "keywords"
    seed(svc, [done, pending])

    sent = []

    def rank_batch(batch):
        sent.extend(a.id for a in batch)
        return {a.id: {"id": a.id, "score": 9, "title_ko": "", "summary": "요약", "reason": "r", "tags": []}
                for a in batch}

    monkeypatch.setattr(service_mod, "select_provider", lambda *a: Provider("gemini", 25, rank_batch))
    assert svc.rescore() == 1
    assert sent == [pending.id]
    data = svc.load()
    assert data["articles"][0]["id"] == pending.id  # 재평가로 점수가 올라 맨 위로
    assert "rescored_at" in data
    assert all(c["scored_by"] == "gemini" for c in svc.load_candidates())


def test_rescore_noop_when_nothing_pending(tmp_path, monkeypatch):
    svc = make_service(tmp_path)
    done = art("a", "done article")
    done.scored_by = "gemini"
    seed(svc, [done])
    monkeypatch.setattr(service_mod, "select_provider", lambda *a: (_ for _ in ()).throw(AssertionError("불필요한 호출")))
    assert svc.rescore() == 0


def test_rescore_noop_when_provider_still_fails(tmp_path, monkeypatch):
    svc = make_service(tmp_path)
    pending = art("b", "pending article")
    pending.scored_by = "keywords"
    seed(svc, [pending])
    before = svc.load()

    def rank_batch(batch):
        raise RuntimeError("503")

    monkeypatch.setattr(service_mod, "select_provider", lambda *a: Provider("gemini", 25, rank_batch))
    assert svc.rescore() == 0
    assert svc.load() == before


def test_is_stale_detects_missed_morning_run():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.service import is_stale

    settings = dataclasses.replace(load_settings(), timezone="Asia/Seoul", daily_hour=8, daily_minute=0)
    kst = ZoneInfo("Asia/Seoul")
    now = datetime(2026, 12, 10, 10, 30, tzinfo=kst)
    yesterday = {"fetched_at": datetime(2026, 12, 9, 20, 0, tzinfo=kst).isoformat()}
    early_today = {"fetched_at": datetime(2026, 12, 10, 7, 42, tzinfo=kst).isoformat()}  # Actions는 07:40
    assert is_stale(yesterday, settings, now)
    assert not is_stale(early_today, settings, now)
    assert not is_stale(yesterday, settings, datetime(2026, 12, 10, 6, 30, tzinfo=kst))  # 아직 아침 수집 시간 전
    assert is_stale(yesterday, settings, datetime(2026, 12, 10, 7, 10, tzinfo=kst))  # 07:10 예약 실행은 전체 수집
    assert is_stale(None, settings, now)
