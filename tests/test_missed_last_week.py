"""지난주 놓친 소식(설계서 4.6·9.8, 2026-12-28): 기간 확장, 저장 페이지, 검증, 지면 주석."""
import copy
from datetime import timedelta

import pytest

from collector import pipeline
from collector.build import build_record
from collector.candidates import load_missed
from collector.fetch import Fetched
from collector.pipeline import group_candidates
from collector.ref import MISSED_SOURCE, document_key, is_missed, weekly_window
from collector.settings import load_settings
from collector.validate import check
from internal import render

from test_internal import WEEK, sample_records

URL = "https://news.example.co.kr/articleView.html?idxno=1"
DISC = {"route": "manual", "agent": "manual", "source_id": MISSED_SOURCE, "query": "사용자 결정"}


def page(day):
    body = "".join(f"<p>신규 팹 설계에 자율이동로봇 전용 충전 공간을 반영하는 방안을 추진하고 있다고 업계가 전했다. 문단 {i}번 내용이 이어진다.</p>" for i in range(12))
    return (f'<html lang="ko"><head><title>새 팹에 로봇 충전 공간</title><meta property="og:site_name" content="시험신문">'
            f'<meta property="article:published_time" content="{day}T09:00:00+09:00"></head><body><article><h1>새 팹에 로봇 충전 공간</h1>{body}</article></body></html>').encode()


def rec_of(day, disc):
    start, end = weekly_window(WEEK)
    g = {"url": URL, "discovery": [disc], "topic_hints": [], "tracks": ["A"]}
    return build_record(g, Fetched(URL, URL, 200, "text/html", page(day), None, "2026-11-30T01:00:00+09:00"), 1, load_settings(), (start, end))[0]


def test_only_missed_items_get_one_extra_week():
    start, _ = weekly_window(WEEK)
    last = (start - timedelta(days=3)).date().isoformat()
    assert rec_of(last, DISC)["status"] == "complete"
    assert rec_of(last, {**DISC, "source_id": None})["reason_codes"] == ["OUT_OF_WINDOW"]          # 보통의 수동 URL은 그대로 기간 밖
    assert rec_of((start - timedelta(days=8)).date().isoformat(), DISC)["reason_codes"] == ["OUT_OF_WINDOW"]     # 한 주보다 오래되면 안 된다


def test_validator_accepts_missed_and_rejects_others():
    start, end = weekly_window(WEEK)
    rec = rec_of((start - timedelta(days=3)).date().isoformat(), DISC)
    doc = {"schema_version": "4.6", "phase": "intake", "revision": 1, "issue_week": WEEK, "window_weeks": 1,
           "window_start": start.isoformat(), "window_end_exclusive": end.isoformat(), "generated_at": end.isoformat(),
           "generator": {"name": "mtcax-collector", "version": "0.1.0", "registry_version": "t", "config_version": "1"},
           "summary": {"records": 1, "complete": 1, "partial": 0, "drop": 0, "paywall": 0}, "records": [rec]}
    lead = load_settings().c["extraction"]["lead_min_chars"]
    assert check(doc, lead)[0] == []
    bad = copy.deepcopy(doc)
    bad["records"][0]["discovery"][0]["source_id"] = None
    assert any(e.startswith("K7") for e in check(bad, lead)[0])


def test_load_missed_stops_on_bad_entry(tmp_path):
    p = tmp_path / "missed.yaml"
    assert load_missed(p) == []
    p.write_text(f"- url: {URL}\n  note: 사용자 결정\n", encoding="utf-8")
    c = load_missed(p)
    assert c[0]["discovery"] == DISC and is_missed(next(iter(group_candidates(c, []).values())))
    p.write_text("- note: 주소 없음\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        load_missed(p)


def test_run_reads_saved_page_and_reopens_out_of_window(tmp_path, monkeypatch):
    """이전 실행에서 기간 밖으로 뺀 자료도 missed.yaml에 적으면 저장 페이지로 다시 판정하고, 사이트에는 접속하지 않는다."""
    start, _ = weekly_window(WEEK)
    st = load_settings()
    monkeypatch.setattr(type(st), "out_dir", lambda self, w: tmp_path / "out")
    monkeypatch.setattr(type(st), "work_dir", lambda self, w: tmp_path / "work")
    asked = []

    class NoNet:
        def __init__(self, cfg): pass
        def browser_available(self): return False
        def prefetch(self, urls, workers, log): asked.extend(urls); return {}
        def get(self, url): asked.append(url); return Fetched(url, url, 200, "text/html", page((start - timedelta(days=3)).date().isoformat()), None, "2026-11-30T01:00:00+09:00")
        def render(self, url): return None
        def close(self): pass
    monkeypatch.setattr(pipeline, "Fetcher", NoNet)
    man = tmp_path / "work" / "manual"
    man.mkdir(parents=True)
    (man / "urls.txt").write_text(URL + "\n", encoding="utf-8")
    did = document_key(URL)[1]
    get = lambda n: next(r for r in pipeline.load_json(tmp_path / "out" / f"mtc-ax-{WEEK.replace('-', '')}-merged-r{n}.json")["records"] if r["doc_id"] == did)
    pipeline.run(st, WEEK, skip_registry=True, force=True, log=lambda *_: None)
    assert get(1)["reason_codes"] == ["OUT_OF_WINDOW"] and asked
    asked.clear()
    (man / "missed.yaml").write_text(f"- url: {URL}\n  note: 사용자 결정\n", encoding="utf-8")
    (man / f"{did}.html").write_bytes(page((start - timedelta(days=3)).date().isoformat()))
    pipeline.run(st, WEEK, skip_registry=True, force=True, log=lambda *_: None)
    assert get(2)["status"] == "complete" and not asked


def test_note_only_when_all_docs_are_missed():
    r = copy.deepcopy(sample_records()[0])
    r["published_date"], r["discovery"] = "2026-11-18", [DISC]
    m = render.missed_docs({r["doc_id"]: r, "x": {"discovery": [], "published_date": "2026-11-25"}})
    assert m == {r["doc_id"]: "2026-11-18"}
    assert render._missed_note({"doc_ids": [r["doc_id"]]}, m) == "지난주 주요 소식으로 보완 · 11월 18일 보도"
    assert render._missed_note({"doc_ids": [r["doc_id"], "x"]}, m) == "" and render._missed_note(None, m) == "" and render._missed_note({"doc_ids": ["x"]}, None) == ""
    t = (render.Path(render.__file__).parent / "templates" / "newsletter-s6.html").read_text(encoding="utf-8")
    assert t.count("<!--IF missed_note-->") == 2
    assert all(part.rfind("출처 · ") > part.rfind("{{title}}") for part in t.split("<!--IF missed_note-->")[:2])      # 제목이 아니라 출처 줄 아래(2026-12-28)
