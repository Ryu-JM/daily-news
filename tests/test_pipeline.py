from datetime import datetime, timedelta, timezone

from app.config import Feed
from app.fetcher import Article, dedupe, filter_recent, normalize_url, parse_feed
from app.ranker import keyword_score, rank_with_keywords

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Critical RCE zero-day actively exploited</title>
<link>https://ex.com/a?utm_source=x</link><description>&lt;p&gt;CVSS 9.8 bug&lt;/p&gt;</description>
<pubDate>Mon, 07 Dec 2026 01:00:00 GMT</pubDate></item>
<item><title>No link item</title></item>
</channel></rss>"""


def art(id, title, cat="security", url=None, hours_ago=1, snippet=""):
    pub = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    return Article(id=id, title=title, url=url or f"https://ex.com/{id}", source="s",
                   category=cat, published=pub, snippet=snippet)


def test_parse_feed_strips_html_and_skips_linkless():
    items = parse_feed(RSS, Feed("Ex", "u", "security"))
    assert len(items) == 1
    assert items[0].snippet == "CVSS 9.8 bug"
    assert items[0].published.startswith("2026-12-07")


def test_normalize_url_drops_tracking():
    assert normalize_url("https://Ex.com/a/?utm_source=x&id=1") == "https://ex.com/a?id=1"


def test_dedupe_by_url_and_title():
    a = art("1", "Same Title", url="https://ex.com/x?utm_medium=y")
    b = art("2", "Other", url="https://ex.com/x")
    c = art("3", "same title!", url="https://ex.com/z")
    assert [x.id for x in dedupe([a, b, c])] == ["1"]


def test_filter_recent_keeps_undated():
    old = art("1", "old", hours_ago=100)
    new = art("2", "new", hours_ago=1)
    undated = art("3", "undated")
    undated.published = None
    assert {a.id for a in filter_recent([old, new, undated], 36)} == {"2", "3"}


def test_keyword_score_prioritises_security_incidents():
    hot, _ = keyword_score(art("1", "Zero-day RCE actively exploited in Chrome"))
    cold, _ = keyword_score(art("2", "Best headphones deals this week", cat="it"))
    assert hot > cold


def test_rank_with_keywords_limits_per_category():
    items = [art(str(i), f"ransomware {i}") for i in range(5)] + [art(f"i{i}", f"AI {i}", cat="it") for i in range(5)]
    ranked = rank_with_keywords(items, top_n=2)
    assert sum(a.category == "security" for a in ranked) == 2
    assert sum(a.category == "it" for a in ranked) == 2
