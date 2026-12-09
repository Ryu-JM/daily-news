from app import ranker
from tests.test_pipeline import art


def scored(id, score, cat="security", source="s"):
    a = art(id, f"title {id}", cat=cat)
    a.score, a.source, a.summary = score, source, f"요약 {id}"
    return a


def test_apply_groups_hides_duplicates_and_links_related():
    a, b, c = scored("a", 7), scored("b", 9, source="보안뉴스"), scored("c", 5)
    merged = ranker.apply_groups([a, b, c], [{"keep": "a", "duplicates": ["b", "zzz"]}])
    assert merged == 1
    assert b.duplicate_of == "a"
    assert a.related == [{"title": "title b", "source": "보안뉴스", "url": b.url}]
    assert a.score == 9  # 묶인 기사 중 가장 높은 점수를 대표가 가진다
    assert c.duplicate_of == ""


def test_apply_groups_ignores_unknown_keep_and_single_member_groups():
    a, b = scored("a", 7), scored("b", 9)
    assert ranker.apply_groups([a, b], [{"keep": "nope", "duplicates": ["a"]}]) == 0
    assert ranker.apply_groups([a, b], [{"keep": "nope", "duplicates": ["a", "b"]}]) == 1
    assert a.duplicate_of == "b"  # keep이 잘못되면 점수가 높은 기사를 대표로


def test_select_top_excludes_duplicates_and_resets_previous_groups():
    arts = [scored("a", 9), scored("b", 8), scored("c", 7)]
    arts[2].duplicate_of = "old"  # 이전 실행의 묶음은 초기화돼야 한다
    provider = ranker.Provider("gemini", 25, lambda b: {}, dedupe=lambda pool: [{"keep": "a", "duplicates": ["b"]}])
    top = ranker.select_top(arts, top_n=5, provider=provider)
    assert [a.id for a in top] == ["a", "c"]
    assert len(arts[0].related) == 1


def test_select_top_survives_dedupe_failure():
    arts = [scored("a", 9), scored("b", 8)]

    def boom(pool):
        raise RuntimeError("503")

    top = ranker.select_top(arts, top_n=5, provider=ranker.Provider("gemini", 25, lambda b: {}, dedupe=boom))
    assert [a.id for a in top] == ["a", "b"]
