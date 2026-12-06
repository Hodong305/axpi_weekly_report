"""오프라인 통합 시험: 로컬 HTTP 서버로 피드·기사·PDF를 흉내 내고 수집 전 과정을 확인한다.
실행: python -m pytest -q tests"""
import copy
import gzip
import json
import shutil
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from collector import ref
from collector.pipeline import package, run
from collector.settings import ROOT, load_settings
from collector.validate import check

WEEK = "2026-W49"   # 기간 2026-11-23(월) ~ 2026-11-30(월) 0시 미만 = 11-23(월)~11-29(일) (KST)
LONG_EN = ("Lam Research said its fleet analytics are now running in production across customer fabs, "
           "cutting chamber matching time for etch tools and flagging drift before it affects yield. ")
LONG_KO = ("예시반도체는 서브팹 순찰 자율이동로봇의 운영 범위를 1개 라인에서 2개 라인으로 확대했다고 밝혔다. "
           "로봇은 배관 누설과 펌프 이상음을 감지하면 보전 담당자에게 점검 요청을 자동으로 등록한다. ")


def article(title, date_published=None, body="", lang="en", canonical=None, extra_head="", paid=False):
    ld = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": title}
    if date_published:
        ld["datePublished"] = date_published
    if paid:
        ld["isAccessibleForFree"] = False
    can = f'<link rel="canonical" href="{canonical}"/>' if canonical else ""
    return (f'<html lang="{lang}"><head><meta charset="utf-8"><title>{title} | Example</title>{can}{extra_head}'
            f'<meta property="og:site_name" content="Example"/>'
            f'<script type="application/ld+json">{json.dumps(ld)}</script></head>'
            f'<body><nav>Home</nav><article><h1>{title}</h1>{body}</article><footer>c</footer></body></html>')


def paras(text, n=3):
    return "".join(f"<p>{text} Paragraph {i + 1}.</p>" for i in range(n))


def make_pdf(text_lines):
    """reportlab 없이 텍스트 PDF를 만든다."""
    content = "BT /F1 11 Tf 50 750 Td 14 TL " + " ".join(f"({t}) Tj T*" for t in text_lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            "<< /Title (Fab AI Whitepaper) /CreationDate (D:20261125090000+09'00') >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs:
        out += f"{o:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


@pytest.fixture()
def site(tmp_path):
    www = tmp_path / "www"
    (www / "news").mkdir(parents=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(www)))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    pages = {
        "news/a1": article("Lam expands fleet AI", "2026-11-24T09:00:00-08:00", paras(LONG_EN), canonical=f"{base}/news/a1"),
        "news/a1-alias": article("Lam expands fleet AI", "2026-11-24T09:00:00-08:00", paras(LONG_EN), canonical=f"{base}/news/a1"),
        "news/ko": article("예시반도체 순찰 로봇 확대", "2026-11-26", paras(LONG_KO), lang="ko"),
        "news/login": article("Members story", "2026-11-25", "<p>짧은 소개만 보입니다.</p><p>로그인 후 전체 기사를 볼 수 있습니다.</p>"),
        "news/old": article("Old story", "2026-11-01T10:00:00+09:00", paras(LONG_EN)),
        "news/future": article("Next week story", "2026-11-30T10:00:00+09:00", paras(LONG_EN)),
        "news/nodate": article("Undated story", None, paras(LONG_EN)),
        "news/paid": article("Paid story", "2026-11-24", paras(LONG_EN), paid=True),
    }
    for k, v in pages.items():
        (www / k).write_text(v, encoding="utf-8")
    (www / "doc.pdf").write_bytes(make_pdf([
        "Fab AI whitepaper describing virtual metrology deployed on etch tools in a production fab.",
        "The deployment covers two lines and reports results measured over eight weeks of operation.",
        "Engineers used the model outputs to schedule chamber maintenance before drift exceeded limits.",
        "This page is part of an offline test fixture for the collector."]))
    rss = ("<?xml version='1.0'?><rss version='2.0'><channel><title>Example</title>"
           f"<item><title>a1</title><link>{base}/news/a1</link><pubDate>Tue, 24 Nov 2026 17:00:00 +0000</pubDate></item>"
           f"<item><title>old</title><link>{base}/news/old-feed</link><pubDate>Sun, 01 Nov 2026 01:00:00 +0000</pubDate></item>"
           f"<item><title>login</title><link>{base}/news/login</link><pubDate>Wed, 25 Nov 2026 01:00:00 +0000</pubDate></item>"
           "</channel></rss>")
    (www / "feed.xml").write_text(rss, encoding="utf-8")
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield base, tmp_path
    server.shutdown()


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/news/err500"):
            self.send_response(500); self.end_headers(); return
        p = self.path.split("?", 1)[0]
        f = Path(self.directory) / p.lstrip("/")
        if f.is_file() and not f.suffix:
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        return super().do_GET()


def make_settings(tmp, base):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    cfg["paths"] = {"work_dir": "work", "out_dir": "out"}
    cfg["collection"].update(per_host_delay_sec=0, fetch_retries=1, retry_backoff_sec=0, browser_fallback=False)
    src = {"registry_version": "test", "sources": [{
        "id": "example-feed", "publisher": "Example Newsroom", "domains": ["127.0.0.1"], "topics": ["T2_EQUIPMENT"],
        "track": "A", "language": "en", "source_type": "company_official", "source_tier": "primary",
        "method": "rss", "feed_url": f"{base}/feed.xml", "verified": True}]}
    (tmp / "config.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    (tmp / "sources.yaml").write_text(yaml.safe_dump(src, allow_unicode=True), encoding="utf-8")
    q = yaml.safe_load((ROOT / "queries.yaml").read_text(encoding="utf-8"))
    q["news_search"]["enabled"] = False          # 시험은 외부 검색을 쓰지 않는다
    (tmp / "queries.yaml").write_text(yaml.safe_dump(q, allow_unicode=True), encoding="utf-8")
    shutil.copytree(ROOT / "prompts", tmp / "prompts")
    return load_settings(tmp)


def llm_files(st, base, agent, fence=False):
    d = st.candidates_dir(WEEK)
    d.mkdir(parents=True, exist_ok=True)
    items = [{"url": f"{base}/news/a1?utm_source=llm", "topic_hints": ["T2"], "track": "A", "found_via": "fleet AI"},
             {"url": f"{base}/news/a1-alias", "topic_hints": ["T2"], "track": "A", "found_via": "alias"},
             {"url": f"{base}/news/ko", "topic_hints": ["T4"], "found_via": "순찰 로봇"},
             {"url": f"{base}/news/old"}, {"url": f"{base}/news/future"}, {"url": f"{base}/news/nodate"},
             {"url": f"{base}/news/paid"}, {"url": f"{base}/doc.pdf", "topic_hints": ["T3"]},
             {"url": f"{base}/news/err500"}, {"url": "not a url"}]
    body = json.dumps({"candidates": items}, ensure_ascii=False)
    if fence:  # 모델별 출력 습관: 앞 설명 + 코드 펜스
        body = "다음은 결과입니다.\n```json\n" + body + "\n```\n"
    (d / f"{agent}-T2.json").write_text(body, encoding="utf-8")


def recs(doc):
    return {r["source_url"].split("/", 3)[-1]: r for r in doc["records"]}


def test_reference_vectors():
    assert ref.document_key(ref.to_ascii_uri("HTTPS://EXAMPLE.ORG:443/news?utm_source=a&id=7#top")) == (
        "https://example.org/news?id=7", "url1_e9c75cf2494b1a86e31e072943071761f56805175a3985878dbe401890893717")
    s, e = ref.weekly_window("2026-W49")
    assert (s.isoformat(), e.isoformat()) == ("2026-11-23T00:00:00+09:00", "2026-11-30T00:00:00+09:00")   # 직전 주 월~일(발행 주 월요일 0시 종료)
    s2, _ = ref.weekly_window("2026-W49", weeks=2)
    assert s2.isoformat() == "2026-11-16T00:00:00+09:00"
    assert ref.attribute(None, "2026-11-30", s, e) == "FUTURE"
    assert ref.attribute("2026-11-29T15:30:00Z", None, s, e) == "FUTURE"
    assert ref.attribute(None, "2026-11-23", s, e) == "WINDOW" and ref.attribute(None, "2026-11-29", s, e) == "WINDOW"
    assert ref.attribute(None, "2026-11-22", s, e) == "OLD"


def test_full_run(site):
    base, tmp = site
    st = make_settings(tmp, base)
    llm_files(st, base, "claude")
    docs, errors = run(st, WEEK, force=True, log=lambda *a: None)
    assert not any(v[0] for v in errors.values()), errors
    m = recs(docs["merged"])
    assert m["news/a1"]["status"] == "complete"
    # 피드·utm 붙은 URL·canonical 별칭이 한 레코드로 합쳐진다
    assert sum(1 for k in m if k.startswith("news/a1")) == 1
    assert {d["agent"] for d in m["news/a1"]["discovery"]} == {"script", "claude"}
    assert m["news/a1"]["published_date"] == "2026-11-24"   # 발행처 현지 날짜
    assert m["news/ko"]["status"] == "complete" and m["news/ko"]["language"] == "ko"
    assert m["doc.pdf"]["status"] == "complete" and m["doc.pdf"]["body"]["scope"] == "pdf"
    assert m["news/login"]["status"] == "partial" and "ACCESS_BLOCKED" in m["news/login"]["reason_codes"]
    assert m["news/old"]["reason_codes"] == ["OUT_OF_WINDOW"]
    assert m["news/paid"]["reason_codes"] == ["PAYWALL"]
    assert m["news/nodate"]["reason_codes"] == ["DATE_UNCERTAIN"]
    assert m["news/err500"]["reason_codes"] == ["FETCH_FAILED"]
    assert "news/future" not in m          # 다음 주 대상
    assert docs["intake"]["summary"]["complete"] == 3
    assert all(r["status"] == "complete" for r in docs["intake"]["records"])

    # 수동 보완 후 재실행 → r2
    man = st.manual_dir(WEEK)
    login_id = m["news/login"]["doc_id"]
    (man / f"{login_id}.html").write_text(article("Members story", "2026-11-25", paras(LONG_EN)), encoding="utf-8")
    (man / "overrides.yaml").write_text(yaml.safe_dump({m["news/nodate"]["doc_id"]: {
        "published_date": "2026-11-25", "note": "원문 하단 날짜"}}), encoding="utf-8")
    docs2, errors2 = run(st, WEEK, force=True, log=lambda *a: None)
    assert not any(v[0] for v in errors2.values()), errors2
    m2 = recs(docs2["merged"])
    assert docs2["merged"]["revision"] == 2
    assert m2["news/login"]["status"] == "complete"
    assert any(a["agent"] == "manual" for a in m2["news/login"]["attempts"])
    assert m2["news/nodate"]["status"] == "complete"
    assert m2["news/a1"]["body"]["sha256"] == m["news/a1"]["body"]["sha256"]
    files, warns = package(st, WEEK, "시험: LLM 탐색 결과 없이 패키징", "tester")
    intake = json.loads(gzip.open(files[0], "rt", encoding="utf-8").read())
    errs, _ = check(intake, st.c["extraction"]["lead_min_chars"], st.c["thresholds"]["intake_min"])
    assert not errs and intake["summary"]["complete"] == 5
    assert any("intake_min" in w for w in warns)   # 5건 < 10건 → 재조사 경고


def _strip_volatile(doc):
    d = copy.deepcopy(doc)
    d.pop("generated_at")
    for r in d["records"]:
        r.pop("attempts")
        r.pop("discovery")
    return d


def test_same_result_regardless_of_llm(site):
    """같은 URL을 어느 LLM이 어떤 형식으로 냈든 discovery 외의 결과가 같아야 한다."""
    base, tmp = site
    out = {}
    for agent, fence in (("claude", False), ("gpt", True), ("gemini", True)):
        root = tmp / agent
        root.mkdir()
        st = make_settings(root, base)
        llm_files(st, base, agent, fence)
        docs, errors = run(st, WEEK, force=True, log=lambda *a: None, skip_registry=True)
        assert not any(v[0] for v in errors.values())
        out[agent] = _strip_volatile(docs["merged"])
    assert out["claude"] == out["gpt"] == out["gemini"]


def test_two_week_window(site):
    base, tmp = site
    st = make_settings(tmp, base)
    llm_files(st, base, "claude")
    docs, _ = run(st, WEEK, weeks=2, force=True, log=lambda *a: None, skip_registry=True)
    assert docs["merged"]["window_start"] == "2026-11-16T00:00:00+09:00"
    assert recs(docs["merged"])["news/old"]["reason_codes"] == ["OUT_OF_WINDOW"]   # 11-01은 2주 밖


def test_design_doc_code_matches_reference():
    """설계서 6장의 코드 블록이 collector/ref.py와 글자 그대로 같아야 한다."""
    import re
    doc = (ROOT / "docs" / "MTC-AX-Unified-Design-v4.7.md").read_text(encoding="utf-8")
    src = (ROOT / "collector" / "ref.py").read_text(encoding="utf-8")
    blocks = re.findall(r"~~~python\n(.*?)~~~", doc, re.S)
    assert len(blocks) == 3
    for block in blocks:
        for func in re.split(r"\n(?=def )", block.strip()):
            assert func.strip() in src, func.splitlines()[0]


def test_placeholder_dates_are_rejected_and_fall_through():
    """설계서 4.4: 1970-01-01 같은 사이트 기본값은 버리고 다음 출처로. 남는 출처가 없으면 DATE_UNCERTAIN(수동 보완), OUT_OF_WINDOW가 아니다."""
    from datetime import date
    from collector.extract import html_metadata, plausible_date
    assert not plausible_date("1970-01-01") and not plausible_date("1900-01-01") and not plausible_date("0001-01-01")
    assert plausible_date("2026-11-17", today=date(2026, 11, 27)) and not plausible_date("2026-12-31", today=date(2026, 11, 27))
    html = ('<html lang="en"><head><title>T</title><script type="application/ld+json">'
            '{"@type":"NewsArticle","headline":"T","datePublished":"1970-01-01T08:00:00+08:00"}</script>'
            '<meta property="article:published_time" content="2026-11-17T09:00:00+08:00"></head><body><p>x</p></body></html>')
    m = html_metadata(html, "https://pr.example.com/english/news/3355")
    assert m["published_date"] == "2026-11-17" and m["date_source"] == "article:published_time"
    assert m["date_rejected"] == ["json-ld datePublished=1970-01-01"]
    only_bad = html.replace('<meta property="article:published_time" content="2026-11-17T09:00:00+08:00">', "")
    m2 = html_metadata(only_bad, "https://pr.example.com/english/news/3355")
    assert m2["published_date"] is None and m2["date_rejected"]


def test_epoch_date_is_not_dropped_and_prior_drop_is_rechecked(site):
    """2026-W48 TSMC 사례: JSON-LD datePublished=1970-01-01(사이트 기본값).
    ① 새 수집기는 OUT_OF_WINDOW가 아니라 DATE_UNCERTAIN(수동 보완)으로 둔다.
    ② 이전 revision에 그 값으로 drop된 기록이 있어도, overrides.yaml로 날짜를 확인하면 다시 조회해 complete가 된다(7.1-4 예외)."""
    base, tmp = site
    (tmp / "www" / "news" / "epoch").write_text(article("Supplier forum", "1970-01-01T08:00:00+08:00", paras(LONG_EN)), encoding="utf-8")
    st = make_settings(tmp, base)
    d = st.candidates_dir(WEEK)
    d.mkdir(parents=True, exist_ok=True)
    (d / "gemini-T1.json").write_text(json.dumps({"candidates": [{"url": f"{base}/news/epoch"}]}), encoding="utf-8")
    docs, _ = run(st, WEEK, force=True, log=lambda *a: None)
    r = recs(docs["merged"])["news/epoch"]
    assert r["status"] == "partial" and r["reason_codes"] == ["DATE_UNCERTAIN"]
    assert any("버린 발행일" in a["observation"] and "1970-01-01" in a["observation"] for a in r["attempts"])

    # 예전 수집기가 만든 r1처럼 drop/OUT_OF_WINDOW/1970-01-01로 바꿔 두고, 담당자가 날짜를 확인해 준다
    out = st.out_dir(WEEK)
    f = next(out.glob("*merged-r1.json"))
    doc = json.loads(f.read_text(encoding="utf-8"))
    for rec in doc["records"]:
        if rec["source_url"].endswith("news/epoch"):
            rec.update(status="drop", reason_codes=["OUT_OF_WINDOW"], published_date="1970-01-01", published_at="1970-01-01T08:00:00+08:00")
            epoch_id = rec["doc_id"]
    f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    (st.manual_dir(WEEK) / "overrides.yaml").write_text(yaml.safe_dump({epoch_id: {
        "published_date": "2026-11-24", "note": "원문 Issued on 확인"}}, allow_unicode=True), encoding="utf-8")
    docs2, _ = run(st, WEEK, force=True, log=lambda *a: None)
    r2 = recs(docs2["merged"])["news/epoch"]
    assert r2["status"] == "complete" and r2["published_date"] == "2026-11-24" and r2["reason_codes"] == []


def test_report_flags_network_blocked_hosts_as_environment_problem():
    """설계서 4.3(2026-12-03): 프록시 403(환경의 네트워크 제한)은 자료 부족과 구분해 리포트 맨 위에 알린다."""
    from collector import report
    obs = "조회 실패: ProxyError: Tunnel connection failed: 403 Forbidden (agent proxy: no rule or network setting allows this host)"
    recs = [{"source_url": "https://a.example.com/x", "attempts": [{"url": "https://a.example.com/x", "observation": obs}]},
            {"source_url": "https://b.example.com/y", "attempts": [{"url": "https://b.example.com/y", "observation": "HTTP 404"}]}]
    logs = [{"note": obs, "url_host": "feed.example.org"}, {"note": "", "url_host": "ok.example.net"}]
    assert report.blocked_hosts(recs, logs) == ["a.example.com", "feed.example.org"]      # HTTP 404 같은 사이트 쪽 실패는 포함하지 않는다
    lines = "\n".join(report.network_block_lines(["a.example.com"], "2026-W49"))
    assert "네트워크 제한으로 막힌 사이트" in lines and "환경 문제" in lines and "제한이 없어야" in lines
    assert report.network_block_lines([], "2026-W49") == []


def test_paper_meta_date_and_metadata_table():
    from collector.extract import html_metadata
    html = ("<html lang='en'><head><meta name='citation_date' content='2026/11/24'/>"
            "<meta name='citation_online_date' content='2026/11/23'/></head><body><main>"
            "<p>Abstract text</p><div class='metatable'><table summary='Additional metadata'>"
            "<tr><td>Subjects:</td><td>cs.CV</td></tr><tr><td>Cite as:</td><td>arXiv:1</td></tr>"
            "</table></div></main></body></html>")
    m = html_metadata(html, "https://arxiv.org/abs/2611.00001")
    assert m["published_date"] == "2026-11-23" and m["date_source"] == "citation_date"
    assert m["has_main_table"] is False
    data = html.replace("<div class='metatable'><table summary='Additional metadata'>", "<div><table>") \
               .replace("Subjects:", "Model").replace("Cite as:", "Acc")
    assert html_metadata(data, "https://x.example/a")["has_main_table"] is True


def test_registry_paging_and_title_filter():
    """피드 다음 쪽 넘기기와 제목 키워드 필터(4.2, 2026-12-03)."""
    from collector.registry import crawl_source, title_passes
    from collector.ref import weekly_window
    kw = {"include": ["반도체", "fab", "robot"], "exclude": ["갤럭시", "Galaxy"]}
    assert title_passes("삼성 반도체 공장 로봇", kw) and not title_passes("갤럭시 AI 지우개", kw)
    assert not title_passes("Odyssey G6 monitor", kw) and title_passes("", kw) and title_passes("아무 제목", None)

    def rss(items):
        body = "".join(f"<item><title>{t}</title><link>https://ex.com/{u}</link><pubDate>{d}</pubDate></item>" for t, u, d in items)
        return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()

    pages = {"https://ex.com/feed": rss([("new fab AI", "a1", "Tue, 01 Dec 2026 01:00:00 GMT")]),
             "https://ex.com/feed?p=2": rss([("robot in fab", "a2", "Wed, 25 Nov 2026 01:00:00 GMT"),
                                             ("Galaxy fab phone", "a3", "Wed, 25 Nov 2026 02:00:00 GMT"),
                                             ("cooking show", "a4", "Wed, 25 Nov 2026 03:00:00 GMT")]),
             "https://ex.com/feed?p=3": rss([("old fab", "a5", "Mon, 10 Nov 2026 01:00:00 GMT")]),
             "https://ex.com/feed?p=4": rss([("older fab", "a6", "Mon, 02 Nov 2026 01:00:00 GMT")])}

    class F:
        def __init__(self): self.calls = []
        def get(self, url):
            self.calls.append(url)
            c = pages.get(url)
            return type("R", (), {"ok": c is not None, "status": 200 if c else 404, "content": c, "content_type": "application/rss+xml",
                                  "final_url": url, "error": None})() if c else None
    f = F()
    src = {"id": "x", "method": "rss", "feed_url": "https://ex.com/feed", "page_url": "https://ex.com/feed?p={page}", "max_pages": 6,
           "keyword_filter": True}
    start, end = weekly_window("2026-W49", 1)
    kept, log = crawl_source(src, f, start, end, 1, 200, kw)
    assert [k["url"].rsplit("/", 1)[1] for k in kept] == ["a2"]          # a1 기간 뒤, a3 제외어, a4 포함어 없음, a5 기간 앞
    assert "https://ex.com/feed?p=4" not in f.calls                     # 기간보다 앞선 쪽에서 멈춘다
    assert log["filtered"] == 2 and "3쪽" in log["note"]


def test_registry_list_pages_coverage_and_repeat_guard():
    """목록 페이지 날짜 읽기·기간 시작에서 멈춤, 같은 쪽 반복 차단, 기간 시작 미도달 경고, 호스트별 동시 조회(2026-12-03)."""
    from collector.registry import crawl_source
    from collector.ref import weekly_window
    from collector.fetch import Fetcher

    def page(items):
        li = "".join(f'<li><div class="text"><strong><a href="/{u}">{t}</a></strong><span class="date">{d} 10:00</span></div></li>'
                     for t, u, d in items)
        return f'<html><body><ul class="news_list">{li}</ul><aside><a href="/ad">광고</a></aside></body></html>'.encode()

    pages = {"https://ex.com/list": page([("반도체 팹 A", "n1", "2026-12-01"), ("반도체 팹 B", "n2", "2026-11-28")]),
             "https://ex.com/list?page=2": page([("반도체 팹 C", "n3", "2026-11-24"), ("반도체 팹 D", "n4", "2026-11-20")]),
             "https://ex.com/list?page=3": page([("반도체 팹 E", "n5", "2026-11-10")])}

    class F:
        def __init__(self, pages): self.calls, self.pages = [], pages
        def get(self, url):
            self.calls.append(url)
            c = self.pages.get(url)
            return type("R", (), {"ok": True, "status": 200, "content": c, "content_type": "text/html",
                                  "final_url": url, "error": None})() if c else None
    start, end = weekly_window("2026-W49", 1)
    src = {"id": "l", "method": "list_html", "list_url": "https://ex.com/list", "list_item_selector": "ul.news_list li",
           "list_selector": "strong a", "list_date_selector": "span.date", "page_url": "https://ex.com/list?page={page}", "max_pages": 9}
    f = F(pages)
    kept, log = crawl_source(src, f, start, end, 1, 200)
    assert sorted(k["url"].rsplit("/", 1)[1] for k in kept) == ["n2", "n3"]     # 광고 링크(항목 밖)·기간 뒤(n1)·기간 앞(n4) 제외
    assert "https://ex.com/list?page=3" not in f.calls and log["covers_start"] is True and log["oldest"] == "2026-11-20"

    same = {"https://ex.com/list": pages["https://ex.com/list"]}
    same.update({f"https://ex.com/list?page={n}": pages["https://ex.com/list"] for n in range(2, 10)})   # 쪽 번호를 무시하는 사이트
    f = F(same)
    kept, log = crawl_source(src, f, start, end, 1, 200)
    assert len(f.calls) == 2 and log["covers_start"] is False and log["oldest"] == "2026-11-28"

    from collector.report import write_report    # noqa: F401  (경고 문구는 아래 run 테스트 대신 직접 확인)
    import collector.report as rp, inspect
    assert "기간 시작을 덮지 못한 피드" in inspect.getsource(rp.write_report)

    fx = Fetcher({"collection": {"fetch_timeout_sec": 1, "fetch_retries": 1, "retry_backoff_sec": 0, "per_host_delay_sec": 0,
                                 "max_bytes": 100, "user_agent": "t", "browser_fallback": False}})
    seen = []
    fx.get = lambda u: seen.append(u) or u
    got = fx.prefetch(["https://a.com/1", "https://b.com/1", "https://a.com/2", "https://a.com/1"], workers=3)
    assert got == {u: u for u in ["https://a.com/1", "https://b.com/1", "https://a.com/2"]} and len(seen) == 3
    assert seen.index("https://a.com/1") < seen.index("https://a.com/2")      # 같은 호스트는 차례로


def test_unresponsive_host_is_given_up():
    """같은 사이트가 연속 host_fail_limit번 응답하지 않으면 이번 실행에서 포기한다(2026-12-03, W49 EE Times)."""
    import requests
    from collector.fetch import Fetcher
    fx = Fetcher({"collection": {"fetch_timeout_sec": 1, "fetch_retries": 3, "retry_backoff_sec": 0, "per_host_delay_sec": 0,
                                 "max_bytes": 100, "user_agent": "t", "browser_fallback": False, "host_fail_limit": 2}})
    calls = []

    def boom(url, **kw):
        calls.append(url)
        raise requests.ReadTimeout("read timed out")
    fx.session.get = boom
    a = fx.get("https://slow.example/1")
    b = fx.get("https://slow.example/2")
    c = fx.get("https://slow.example/3")
    assert len(calls) == 2 and a.status is None                    # 첫 글에서 두 번 실패하면 재시도를 멈춘다
    assert "HostSkipped" in b.error and "HostSkipped" in c.error and fx.skipped == {"slow.example": 2}


def test_news_search_unwrap_and_queries(site):
    """고정 목록 순회 ② 검색어(D1, 2026-12-03 D3로 추가): Bing 결과 링크를 원문으로 풀고, 기간·제외 도메인·제목 필터를 거친다. 스키마 그대로 route=registry."""
    from collector.search import build_queries, search_news, unwrap
    from collector.fetch import Fetcher
    from collector.ref import weekly_window
    base, tmp = site
    assert unwrap("http://www.bing.com/news/apiclick.aspx?ref=FexRss&url=https%3a%2f%2fex.com%2fa&c=1") == "https://ex.com/a"
    assert unwrap("https://ex.com/b") == "https://ex.com/b"
    q = {"news_search": {"enabled": True, "competitor_terms": {"ko": ["팹 AI"]}, "competitors": [{"names": {"ko": ["SK하이닉스"]}}],
                         "queries": [{"q": "fab robot", "lang": "en", "topics": ["T4_PHYSICAL_AI"]}]}}
    assert build_queries(q) == [("fab robot", "en", ["T4_PHYSICAL_AI"]), ("SK하이닉스 팹 AI", "ko", ["T1_CHIPMAKER"])]
    feed = ('<?xml version="1.0"?><rss version="2.0"><channel><title>s</title>'
            '<item><title>SK hynix fab AI</title><link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fnews.ex.com%2fa1</link><pubDate>Wed, 25 Nov 2026 01:00:00 GMT</pubDate></item>'
            '<item><title>fab AI repost</title><link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fwww.msn.com%2fx</link><pubDate>Wed, 25 Nov 2026 01:00:00 GMT</pubDate></item>'
            '<item><title>fab AI old</title><link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fnews.ex.com%2fold</link><pubDate>Mon, 02 Nov 2026 01:00:00 GMT</pubDate></item>'
            '<item><title>Galaxy fab</title><link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fnews.ex.com%2fg</link><pubDate>Wed, 25 Nov 2026 01:00:00 GMT</pubDate></item>'
            '</channel></rss>')
    q["news_search"].update(endpoint=f"{base}/search.xml?q={{q}}&m={{mkt}}", exclude_domains=["msn.com"])
    q["news_search"]["queries"] = []
    q["news_search"]["competitors"] = [{"names": {"en": ["SK hynix"]}}]
    q["news_search"]["competitor_terms"] = {"en": ["fab AI"]}
    (tmp / "www" / "search.xml").write_text(feed, encoding="utf-8")
    st = make_settings(tmp, base)
    start, end = weekly_window("2026-W49", 1)
    cands, logs = search_news(q, Fetcher(st.c), start, end, 1, {"include": ["fab"], "exclude": ["Galaxy"]}, log=lambda *a: None)
    assert [c["url"] for c in cands] == ["https://news.ex.com/a1"]
    assert cands[0]["discovery"] == {"route": "registry", "agent": "script", "source_id": "news_search", "query": "SK hynix fab AI"}
    assert logs[0]["kept"] == 1 and logs[0]["status"] == 200


def test_browser_launch_failure_does_not_stop_run(monkeypatch):
    """playwright는 있는데 브라우저가 없으면 렌더링 재시도만 건너뛴다(2026-12-03, W49 비교 실행에서 발견)."""
    pytest.importorskip("playwright.sync_api")
    import playwright.sync_api as pw
    from collector.fetch import Fetcher

    class Chromium:
        def launch(self, **kw):
            raise RuntimeError("Executable doesn't exist\nmore")

    class PW:
        chromium = Chromium()
        def start(self): return self
        def stop(self): pass
    monkeypatch.setattr(pw, "sync_playwright", lambda: PW())
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    cfg["collection"]["browser_executable"] = "/nonexistent/chrome"
    f = Fetcher(cfg)
    assert f.render("https://example.com/") is None
    assert f.browser_error.startswith("RuntimeError: Executable") and not f.browser_available()
    f.close()


def test_body_links_are_percent_encoded():
    """본문 링크에 공백·한자가 그대로 있으면 스키마 uri 검증에 걸린다(W49 디지털투데이 태그 링크, 2026-12-03)."""
    from collector.extract import dedupe_links
    got = dedupe_links([("https://www.digitaltoday.co.kr/jp/list?sc_word=MINIMAL Fab", "a"),
                        ("https://www.digitaltoday.co.kr/jp/list?sc_word=半導体", "b"), ("https://ex.com/a%20b", "c")],
                       "https://www.digitaltoday.co.kr/jp/view/1")
    assert [g["url"] for g in got] == ["https://www.digitaltoday.co.kr/jp/list?sc_word=MINIMAL%20Fab",
                                       "https://www.digitaltoday.co.kr/jp/list?sc_word=%E5%8D%8A%E5%B0%8E%E4%BD%93", "https://ex.com/a%20b"]


def test_title_exclude_words_market_and_hr():
    """뉴스 검색 제외어(2026-12-04): 인사·주가 기사는 빼고, 부분 일치로 다른 낱말(stocker·quadruped·주식회사)을 잘못 빼지 않는다."""
    from pathlib import Path
    import yaml
    from collector.registry import title_passes
    kw = yaml.safe_load(open(Path(__file__).resolve().parents[1] / "config.yaml", encoding="utf-8"))["collection"]["registry_keywords"]
    for t in ["Intel Shares Rise 5.38% Amid AI-Linked Foundry News", "삼성전자, 임원 131명 승진…AI·로봇·파운드리",
              "SK하이닉스 ADR·마이크론 7% 급등", "Nanya Technology stock: EUV tools planned for Fab 5A"]:
        assert not title_passes(t, kw), t
    for t in ["AMHS stocker robot in semiconductor fab", "Quadruped robot patrols fab", "OO 주식회사, 반도체 검사 AI 공급"]:
        assert title_passes(t, kw), t


def test_manufacturing_filter_uses_title_and_summary():
    """keyword_filter: manufacturing(2026-12-04): 제조 현장 낱말로 제목+피드 요약을 거른다. 넓은 필터(true)는 '로봇'만으로도 통과."""
    from collector.registry import crawl_source
    from collector.ref import weekly_window
    kw = {"include": ["robot", "chip"], "exclude": ["Holiday"], "manufacturing": ["fab", "factory", "yield", "공장"]}

    def item(t, u, s):
        return f"<item><title>{t}</title><link>https://ex.com/{u}</link><description>{s}</description><pubDate>Wed, 25 Nov 2026 01:00:00 GMT</pubDate></item>"
    feed = ('<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>'
            + item("Robots in warehouses", "w", "Logistics robots pick parcels.")
            + item("Vention cuts programming time", "v", "&lt;p&gt;Factory cells now set up in minutes.&lt;/p&gt;")
            + item("Why AI struggles to reuse chip designs", "d", "EDA flows and verification.")
            + item("Holiday robot sale in the fab shop", "h", "")
            + item("삼성 반도체 공장 무인화 로봇팀", "s", "") + "</channel></rss>").encode()

    class F:
        def get(self, url):
            return type("R", (), {"ok": True, "status": 200, "content": feed, "content_type": "application/rss+xml",
                                  "final_url": url, "error": None})()
    start, end = weekly_window("2026-W49", 1)
    src = {"id": "x", "method": "rss", "feed_url": "https://ex.com/feed", "keyword_filter": "manufacturing"}
    kept, log = crawl_source(src, F(), start, end, 1, 200, kw)
    assert sorted(k["url"].rsplit("/", 1)[1] for k in kept) == ["s", "v"]          # v는 요약의 Factory로 통과, h는 제외어
    src["keyword_filter"] = True
    kept, _ = crawl_source(src, F(), start, end, 1, 200, kw)
    assert sorted(k["url"].rsplit("/", 1)[1] for k in kept) == ["d", "w"]          # 넓은 필터는 제목만, robot·chip이면 통과


def test_official_domains_make_unlisted_newsroom_company_official():
    """sources.yaml에 없는 회사 공식 도메인도 collection.official_domains에 있으면 company_official(이미지 정책 대상, 2026-12-06)."""
    from collector.build import official_type
    from collector.settings import load_settings
    s = load_settings()
    s.c["collection"]["official_domains"] = ["umc.com", "agibot.com.cn"]
    assert official_type(s, "www.umc.com") == "company_official"
    assert official_type(s, "news.agibot.com.cn") == "company_official"
    assert official_type(s, "money.udn.com") == "other"
