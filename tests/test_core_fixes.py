from datetime import datetime
from types import SimpleNamespace

import pytest

from collector import discovery
from collector.ref import KST, weekly_window
from collector.search import search_news
from runner.cli import resolve_issue_week


def test_request_iso_rollover_and_invalid_tokens():
    sunday = datetime(2026, 12, 13, 19, tzinfo=KST)
    assert resolve_issue_week("W51", sunday) == "2026-W51"
    assert resolve_issue_week("W01", datetime(2027, 1, 3, tzinfo=KST)) == "2027-W01"
    for token in ("W50", "2026-W00", "2027-W53", "", "W51 W52"):
        with pytest.raises(ValueError):
            resolve_issue_week(token, sunday)
    with pytest.raises(ValueError):
        resolve_issue_week("W51", datetime(2026, 12, 14, tzinfo=KST))


def test_search_continues_through_ninth_item_and_next_page():
    def get(url):
        first = "page2" not in url
        link = '<atom:link rel="next" href="https://example.org/page2"/>' if first else ""
        entries = "".join(f"<item><title>fab AI</title><link>https://example.org/{n}</link></item>"
                          for n in (range(9) if first else [9]))
        raw = f'<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>{link}{entries}</channel></rss>'
        return SimpleNamespace(content=raw.encode(), ok=True, status=200)
    config = {"news_search": {"enabled": True, "queries": [{"q": "fab"}],
                              "max_per_query": 8, "endpoint": "https://example.org/page1"}}
    items, logs = search_news(config, SimpleNamespace(get=get), *weekly_window("2026-W51"), 1)
    assert len(items) == 10 and logs[0]["remaining"] == 0
    assert logs[0]["pages"] == 2


def test_unresolved_minimum_blocks_even_with_all_responses(tmp_path, monkeypatch):
    settings = SimpleNamespace(c={"thresholds": {"intake_min": 10}}, queries={},
                               out_dir=lambda week: tmp_path, work_dir=lambda week: tmp_path)
    monkeypatch.setattr(discovery, "requested_resurvey_topics", lambda *args: ["T2"])
    monkeypatch.setattr(discovery, "evaluate_tasks", lambda *args, **kwargs: [{"topic": "T2", "status": "complete"}])
    for count in (7, 8, 10):
        merged = {"revision": 1, "summary": {"complete": count}, "window_start": "a",
                  "window_end_exclusive": "b", "window_weeks": 1}
        result = discovery.evaluate(settings, "2026-W51", merged, {}, tmp_path)
        assert result["ok"] == (count == 10)
        assert result["resurvey"]["responses_done"]
        result = discovery.evaluate(settings, "2026-W51", merged, {"registry": [{"id": "required", "status": 503}]}, tmp_path)
        assert not result["ok"]


def test_fifty_unavailable_official_documents_are_retained():
    records = [{"doc_id": str(i), "source_url": f"https://news.example/{i}", "status": "partial",
                "source_type": "company_official", "reason_codes": ["FETCH_FAILED"]} for i in range(50)]
    assert len(discovery.dropouts(SimpleNamespace(queries={}), {"records": records})) == 50


@pytest.mark.parametrize("first,second,third,expected", [(48, 82, 65, 65), (85, 45, 60, 60), (85, 63, 90, 85)])
def test_arbitration_keeps_the_median_assessment(monkeypatch, first, second, third, expected):
    from internal import score
    monkeypatch.setattr(score, "_user", lambda *args: "source")
    monkeypatch.setattr(score, "_validator", lambda *args: None)
    monkeypatch.setattr(score, "apply_result", lambda e, *args: e.update(score={"total": third}))
    judge = SimpleNamespace(ask=lambda *args: {})
    selected, total = score.arbitrate(judge, {"score": {"total": first}}, {"score": {"total": second}}, {}, {}, {})
    assert selected["score"]["total"] == expected and total == third
    assert score.arbitrate(judge, {}, None, {}, {}, {}) == (None, None)


def test_retry_after_then_success(monkeypatch):
    from collector.fetch import Fetcher
    from collector.settings import load_settings
    fetcher = Fetcher(load_settings().c)
    fetcher.retries = 2
    sleeps = []
    monkeypatch.setattr("collector.fetch.time.sleep", sleeps.append)
    replies = iter([429, 200])
    url = "https://example.org/news"
    def get(*args, **kwargs):
        return SimpleNamespace(status_code=next(replies), url=url, headers={"Retry-After": "7"},
                               history=[], iter_content=lambda size: [b"article"])
    monkeypatch.setattr(fetcher.session, "get", get)
    assert fetcher.get(url).status == 200
    assert sleeps[0] >= 7
    fetcher.close()


def test_official_title_filter_and_rejection_audit():
    from collector.registry import crawl_source
    raw = b'<rss version="2.0"><channel><item><title>Update</title><link>https://example.org/news</link></item></channel></rss>'
    fetcher = SimpleNamespace(get=lambda url: SimpleNamespace(content=raw, status=200, ok=True))
    src = {"id": "news", "method": "rss", "feed_url": "https://example.org/rss",
           "source_type": "company_official", "topics": ["T1_CHIPMAKER"], "keyword_filter": True}
    args = [fetcher, *weekly_window("2026-W51"), 1, 100, {"include": ["AI"]}]
    assert len(crawl_source(src, *args)[0]) == 1
    src["source_type"] = "news"
    assert crawl_source(src, *args)[1]["rejected"][0]["url"] == "https://example.org/news"
