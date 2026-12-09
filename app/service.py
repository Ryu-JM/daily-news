"""수집 → 랭킹 → 저장 파이프라인과 실행 상태 관리."""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone

from .config import Settings, load_feeds
from .fetcher import fetch_all
from .ranker import rank

log = logging.getLogger(__name__)


class NewsService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self.running = False
        self.last_error: str | None = None

    # -- 저장소 ---------------------------------------------------------------
    def load(self) -> dict | None:
        path = self.settings.data_file
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _save(self, payload: dict) -> None:
        path = self.settings.data_file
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
                }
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

    def refresh_in_background(self) -> bool:
        if self.running:
            return False
        threading.Thread(target=self.refresh, daemon=True).start()
        return True
