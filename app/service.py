"""수집 → 랭킹 → 저장 파이프라인과 실행 상태 관리."""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import Settings, load_feeds
from .fetcher import Article, fetch_all
from .ranker import rank, rank_with_provider, select_provider, select_top

log = logging.getLogger(__name__)

# 예약 시각보다 조금 일찍 수집한 것도 "오늘 수집"으로 본다 (Actions는 07:40에 돌고 설정은 08:00)
STALE_GRACE = timedelta(hours=1)


def is_stale(data: dict | None, settings: Settings, now: datetime | None = None) -> bool:
    """오늘 아침 예약 수집이 빠졌으면 True (PC가 꺼져 있었거나 GitHub가 예약 실행을 건너뛴 경우)."""
    if not data or not data.get("fetched_at"):
        return True
    tz = ZoneInfo(settings.timezone)
    now = (now or datetime.now(tz)).astimezone(tz)
    today_run = now.replace(hour=settings.daily_hour, minute=settings.daily_minute, second=0, microsecond=0)
    last = datetime.fromisoformat(data["fetched_at"]).astimezone(tz)
    cutoff = today_run - STALE_GRACE
    return now >= cutoff and last < cutoff


class NewsService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self.running = False
        self.last_error: str | None = None

    # -- 저장소 ---------------------------------------------------------------
    @property
    def candidates_file(self):
        # 선별 전 전체 후보(점수 포함). 키워드로 채워진 기사를 나중에 재평가할 때 쓴다
        return self.settings.data_file.with_name("candidates.json")

    def load(self) -> dict | None:
        return self._read(self.settings.data_file)

    def load_candidates(self) -> list[dict] | None:
        return self._read(self.candidates_file)

    @staticmethod
    def _read(path):
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _save(self, payload: dict, candidates: list[Article] | None = None) -> None:
        self._write(self.settings.data_file, payload)
        if candidates is not None:
            self._write(self.candidates_file, [a.to_dict() for a in candidates])

    @staticmethod
    def _write(path, payload) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    # -- 파이프라인 -----------------------------------------------------------
    def refresh(self) -> bool:
        """뉴스를 다시 수집한다. 이미 실행 중이면 False."""
        if not self._lock.acquire(blocking=False):
            return False
        self.running = True
        self.last_error = None
        try:
            started = datetime.now(timezone.utc)
            feeds = load_feeds(self.settings.feeds_file)
            result = fetch_all(feeds, self.settings.lookback_hours)
            log.info("후보 기사 %d건 수집 (실패 피드 %d개)", len(result.articles), len(result.errors))
            selected, method = rank(
                result.articles, self.settings.top_n, self.settings.model, self.settings.gemini_models
            )
            self._save(
                {
                    "fetched_at": started.isoformat(),
                    "method": method,
                    "candidate_count": len(result.articles),
                    "feed_errors": result.errors,
                    "articles": [a.to_dict() for a in selected],
                },
                candidates=result.articles,
            )
            log.info("기사 %d건 선별 완료 (%s)", len(selected), method)
            return True
        except Exception as exc:
            log.exception("뉴스 갱신 실패")
            self.last_error = str(exc)
            return True
        finally:
            self.running = False
            self._lock.release()

    def rescore(self) -> int:
        """키워드로 점수가 매겨진 후보만 LLM으로 다시 평가하고 선별을 갱신한다.

        재평가에 성공한 기사 수를 반환 (0이면 바뀐 것 없음, 저장하지 않음).
        """
        data, raw = self.load(), self.load_candidates()
        if not data or not raw:
            log.info("재평가: 저장된 후보가 없습니다")
            return 0
        fields = Article.__dataclass_fields__
        articles = [Article(**{k: v for k, v in c.items() if k in fields}) for c in raw]
        pending = [a for a in articles if a.scored_by in ("", "keywords")]
        if not pending:
            log.info("재평가: 키워드로 채워진 기사가 없습니다")
            return 0
        provider = select_provider(self.settings.model, self.settings.gemini_models)
        if provider is None:
            log.info("재평가: LLM 키가 없습니다")
            return 0
        log.info("재평가: 키워드 점수 기사 %d건을 %s로 다시 평가", len(pending), provider.name)
        if rank_with_provider(pending, self.settings.top_n, provider, dedupe=False) is None:
            return 0
        improved = sum(a.scored_by == provider.name for a in pending)
        if improved == 0:
            return 0
        selected = select_top(articles, self.settings.top_n, provider)  # 전체 후보로 다시 중복 묶기
        payload = {
            **data,
            "method": provider.name,
            "rescored_at": datetime.now(timezone.utc).isoformat(),
            "articles": [a.to_dict() for a in selected],
        }
        self._save(payload, candidates=articles)
        log.info("재평가: %d건 평가 완료, 남은 키워드 기사 %d건", improved, len(pending) - improved)
        return improved

    def refresh_in_background(self) -> bool:
        if self.running:
            return False
        threading.Thread(target=self.refresh, daemon=True).start()
        return True
