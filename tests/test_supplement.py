"""본문 속 링크 보존(4.4)과 사외 보강 수집 루프·승인 최소화(9.12)."""
import json

import jsonschema

from collector import candidates as cand
from collector.extract import dedupe_links, html_links, markdown_links
from collector.settings import ROOT, load_settings
from internal.pipeline import Interrupted, Pipeline
from internal import settings as settings_mod
from internal.llm import Judge
from internal.pipeline import ConsoleIO

from test_internal import WEEK, FakeClient, make_package, make_record, sample_records
from test_selection_rules import edits, no_hold_records, pipe as pipe_cfg, rescore_client

PAGE = "https://news.example.com/a/story.html"
HTML = """<html><body><nav><a href="/home">Home</a></nav><article><h1>Title</h1>
<p>Lam said in a <a href="https://newsroom.lam.com/release-1">press release</a> that fleet analytics run in production across
fabs, cutting matching time by 30 percent over many weeks of operations and more text here to pass the extractor.</p>
<p>See <a href="/docs/report.pdf">the report</a>, <a href="https://twitter.com/share?u=x">share</a>,
<a href="mailto:a@b.c">mail</a> and <a href="https://newsroom.lam.com/release-1#top">again</a>. More words to keep it.</p>
</article><footer><a href="/privacy">Privacy</a></footer></body></html>"""


# 본문 속 링크 ----------------------------------------------------------------------

def test_html_links_keep_body_links_only():
    links = html_links(HTML, PAGE)
    assert [l["url"] for l in links] == ["https://newsroom.lam.com/release-1", "https://news.example.com/docs/report.pdf"]
    assert links[0]["text"] == "press release"          # 메뉴·꼬리말·공유 버튼·메일 주소·같은 URL 반복은 뺀다


def test_markdown_links_and_limits():
    md = "자세한 내용은 [보도자료](https://corp.example.com/pr/1)와 https://corp.example.com/ir.pdf, 그리고 " + PAGE
    assert [l["url"] for l in markdown_links(md, PAGE)] == ["https://corp.example.com/pr/1", "https://corp.example.com/ir.pdf"]
    many = [(f"https://e.com/{i}", None) for i in range(40)]
    assert len(dedupe_links(many, PAGE)) == 30


def test_links_with_non_ascii_are_percent_encoded_and_pass_uri_format():
    # 국내 기사 본문의 태그 검색 링크(…?sc_word=삼성전자)는 그대로 두면 스키마 'uri' 형식 검사에 걸린다(2026-W50 r1).
    raw = "https://www.mstoday.co.kr/news/articleList.html?sc_area=K&sc_word=삼성전자&view_type=sm"
    links = dedupe_links([(raw, "삼성전자"), ("https://e.com/a%20b?q=%ED%95%9C", None)], PAGE)
    assert links[0]["url"] == ("https://www.mstoday.co.kr/news/articleList.html?sc_area=K"
                               "&sc_word=%EC%82%BC%EC%84%B1%EC%A0%84%EC%9E%90&view_type=sm")
    assert links[1]["url"] == "https://e.com/a%20b?q=%ED%95%9C"          # 이미 인코딩된 주소는 그대로
    schema = json.loads((ROOT / "schema" / "MTC-AX-collection-v4.6.schema.json").read_text(encoding="utf-8"))
    rec = make_record("https://lam.example.org/news/x", "t", "Lam Research", "2026-11-24", ["x" * 60, "y" * 60])
    rec["links"] = links
    doc_schema = dict(schema["$defs"]["record"], **{"$defs": schema["$defs"]})
    checker = jsonschema.Draft202012Validator.FORMAT_CHECKER
    assert list(jsonschema.Draft202012Validator(doc_schema, format_checker=checker).iter_errors(rec)) == []


def test_previous_revision_links_are_normalized_when_reused():
    # 2회차 이후에는 이전 revision의 complete 레코드를 그대로 가져온다. 인코딩 전 revision의 links도 맞춰야 검증을 통과한다.
    from collector.extract import normalize_record_links
    rec = {"links": [{"url": "https://e.com/list?sc_word=반도체", "text": "#반도체"}]}
    assert normalize_record_links(rec)["links"] == [{"url": "https://e.com/list?sc_word=%EB%B0%98%EB%8F%84%EC%B2%B4",
                                                     "text": "#반도체"}]
    assert normalize_record_links({"links": []}) == {"links": []}


def test_schema_accepts_links_and_body_link_route():
    schema = json.loads((ROOT / "schema" / "MTC-AX-collection-v4.6.schema.json").read_text(encoding="utf-8"))
    rec = make_record("https://lam.example.org/news/x", "t", "Lam Research", "2026-11-24", ["x" * 60, "y" * 60])
    rec["links"] = [{"url": "https://newsroom.lam.com/release-1", "text": "press release"}]
    rec["discovery"] = [{"route": "body_link", "agent": "script", "source_id": None, "query": "[보강] url1_x 본문 링크"}]
    doc_schema = dict(schema["$defs"]["record"], **{"$defs": schema["$defs"]})
    assert list(jsonschema.Draft202012Validator(doc_schema).iter_errors(rec)) == []
    rec["links"] = [{"url": "ftp://x", "text": None}]
    assert list(jsonschema.Draft202012Validator(doc_schema).iter_errors(rec))


# 수집기: 보강 후보 -------------------------------------------------------------------

def test_supplement_candidates_from_body_links_and_llm_file(tmp_path):
    sup = tmp_path / "manual" / cand.SUPPLEMENT_FILE
    sup.parent.mkdir(parents=True)
    links = [{"url": f"https://news.example.com/other/{i}", "text": None} for i in range(6)]
    links.append({"url": "https://corp.example.com/newsroom/pr-1", "text": "보도자료"})
    sup.write_text(json.dumps({"targets": [{"doc_id": "url1_aaa", "url": PAGE, "links": links}]}), encoding="utf-8")
    got = cand.load_supplement_links(sup)
    assert len(got) == 5 and got[0]["url"] == "https://corp.example.com/newsroom/pr-1"       # 다른 사이트·보도자료 경로 먼저
    assert got[0]["discovery"] == {"route": "body_link", "agent": "script", "source_id": None, "query": "[보강] url1_aaa 본문 링크"}
    cdir = tmp_path / "candidates"
    cdir.mkdir()
    (cdir / "claude-supplement.json").write_text(json.dumps({"candidates": [
        {"url": "https://corp.example.com/pr/2", "for_doc": "url1_aaa", "found_via": "Vague Co newsroom"}]}), encoding="utf-8")
    cands, logs = cand.load_candidate_files(cdir)
    assert logs[0]["topic"] == "보강" and logs[0]["valid"] == 1
    assert cands[0]["discovery"]["query"] == "[보강] url1_aaa Vague Co newsroom" and cands[0]["topic_hints"] == []


def test_supplement_prompt_lists_targets():
    from datetime import datetime
    st = load_settings()
    t = [{"doc_id": "url1_aaa", "url": PAGE, "title": "Company announces new initiative", "publisher": "Vague Co",
          "published_date": "2026-11-24"}]
    text = cand.render_supplement_prompt(st, t, datetime(2026, 11, 22), datetime(2026, 11, 29))
    assert "[보강 탐색]" in text and "doc_id: url1_aaa" in text and "Company announces new initiative · Vague Co" in text
    assert '"for_doc"' in text and "{{" not in text


# 사내(사외 프로필): S2X 보강 수집 루프 ---------------------------------------------------------

def ext_pipe(tmp, client, answers=()):
    return Pipeline(settings_mod.load(data_root=tmp, profile="external"), Judge(client), ConsoleIO(list(answers), interactive=False))


def test_supplement_loop_writes_targets_and_promotes_when_new_source_advances(tmp_path, monkeypatch, capsys):
    recs = sample_records()
    vague = next(r for r in recs if r["publisher"] == "Vague Co")
    vague["links"] = [{"url": "https://vague.example.com/newsroom/fab-ai", "text": "보도자료"}]
    pkg = make_package(tmp_path, recs)
    client = FakeClient()
    assert ext_pipe(tmp_path, client).start(pkg) == 5
    out = capsys.readouterr().out
    assert "S2X 보강 수집 … 분야를 정하지 못한 자료 1건(본문 링크가 있는 자료 1건)" in out and "--supplement" in out
    sup = json.loads((tmp_path / "work" / WEEK / "manual" / "supplement.json").read_text(encoding="utf-8"))
    assert [t["doc_id"] for t in sup["targets"]] == [vague["doc_id"]] and sup["targets"][0]["links"] == vague["links"]
    # 수집기가 보강 자료를 가져와 r2를 만들었다고 본다(본문 속 링크를 따라간 1차 출처)
    new = make_record("https://vague.example.com/newsroom/fab-ai", "Vague Co puts chamber matching AI into fab operation",
                      "Vague Co", "2026-11-24", ["Vague Co said its chamber matching analytics now run in fab operation across two lines.",
                                                 "Engineers schedule maintenance using the model outputs every week in the plant."])
    new["discovery"] = [{"route": "body_link", "agent": "script", "source_id": None, "query": f"[보강] {vague['doc_id']} 본문 링크"}]
    make_package(tmp_path, recs + [new], revision=2)
    monkeypatch.setattr(Pipeline, "step_S3", lambda self: (_ for _ in ()).throw(Interrupted()))     # S2X 결과만 본다
    calls_before = len(client.calls)
    assert ext_pipe(tmp_path, client).resume() == 2
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert st["stage"] == "S3" and st["supplement"]["status"] == "done"
    assert st["supplement"]["added"] == [new["doc_id"]] and st["supplement"]["promoted"] == [vague["doc_id"]]
    assert st["fit"][vague["doc_id"]]["decision"] == "ADVANCE" and "보강으로 진행" in st["fit"][vague["doc_id"]]["flags"]
    assert st["metrics"]["supplement"] == {"targets": 1, "added": 1, "promoted": 1, "unhandled": 0}
    judged = [u for n, u in client.calls[calls_before:] if n == "s2_fit"]
    assert len(judged) == 1 and new["doc_id"] in judged[0]              # 이전 자료는 저장된 응답을 쓴다(새 자료만 판정)


def test_new_revision_without_evidence_for_target_keeps_waiting(tmp_path, monkeypatch, capsys):
    """보강 완료 판정(4.5.1): 새 revision이 와도 대상 자료를 가리키는 수집 기록이나 검색 근거가 없으면 다시 멈춘다."""
    recs = sample_records()
    vague = next(r for r in recs if r["publisher"] == "Vague Co")
    pkg = make_package(tmp_path, recs)
    client = FakeClient()
    assert ext_pipe(tmp_path, client).start(pkg) == 5
    make_package(tmp_path, recs, revision=2)                  # 다시 수집만 하고 보강 답은 없음
    capsys.readouterr()
    assert ext_pipe(tmp_path, client).resume() == 5
    assert f"처리 근거가 없는 보강 대상 1건: {vague['doc_id']}" in capsys.readouterr().out
    # 검색 근거(manifest)가 있으면 후보 0건이어도 처리된 것으로 본다
    make_package(tmp_path, recs, revision=3, mutate_manifest=lambda m: m.update(discovery={"supplement": {
        "targets": {vague["doc_id"]: {"body_link_docs": [], "llm_docs": [], "searched_by": ["gpt"]}}}}))
    monkeypatch.setattr(Pipeline, "step_S3", lambda self: (_ for _ in ()).throw(Interrupted()))
    assert ext_pipe(tmp_path, client).resume() == 2
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert st["stage"] == "S3" and st["supplement"]["status"] == "done" and st["supplement"]["unhandled"] == []


def test_supplement_loop_is_off_inside_and_skipped_without_new_package(tmp_path):
    pkg = make_package(tmp_path, sample_records())
    p = Pipeline(settings_mod.load(data_root=tmp_path), Judge(FakeClient()), ConsoleIO([], interactive=False))
    assert p.start(pkg) == 4 and p.state["stage"] == "R1" and p.state.get("supplement") is None      # 사내: 보강 없음
    assert not (tmp_path / "work").exists()


# 사외 승인 최소화 -------------------------------------------------------------------------

def test_rescore_crossing_not_asked_when_rescore_ask_false(tmp_path, capsys):
    pkg = make_package(tmp_path, no_hold_records())
    assert pipe_cfg(tmp_path, rescore_client(), rescore_ask=False).start(pkg) == 4
    out = capsys.readouterr().out
    assert "━━ 재채점 확인 ━━" not in out and "1차 편성(핵심)을 유지합니다" in out
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    ev = next(e for e in st["events"] if e["subject"] == "예시반도체")
    assert st["stage"] == "R2" and ev["slot"] == "core" and "재채점 확인" in ev["flags"]
    d = [x for x in edits(tmp_path) if x["action"] == "rescore_decision"]
    assert len(d) == 1 and d[0]["auto"] is True and d[0]["chosen"] == "core"


def test_review1_never_auto_approves_and_logs_unasked_points(tmp_path, capsys):
    pkg = make_package(tmp_path, sample_records())                   # 보류 자료가 있어도
    assert pipe_cfg(tmp_path, FakeClient(), review1_ask="never").start(pkg) == 4
    out = capsys.readouterr().out
    assert "사외 설정(review1_ask: never)이라 묻지 않고" in out and " · 보류 사건 1건(H1 분야 판정 불가)" in out
    a = [x for x in edits(tmp_path) if x["action"] == "auto_approve"]
    assert len(a) == 1 and a[0]["unasked"] and a[0]["unasked"][0].startswith("보류 사건 1건")


def test_external_profile_turns_on_minimal_approvals():
    ext = settings_mod.load(profile="external").internal
    base = settings_mod.load().internal
    assert (ext["supplement_loop"], ext["review1_ask"], ext["rescore_ask"]) == (True, "never", False)
    assert (base["supplement_loop"], base["review1_ask"], base["rescore_ask"]) == (False, "when_needed", True)


def test_body_link_collected_but_not_in_intake_counts_as_handled(tmp_path, monkeypatch, capsys):
    """본문 링크를 수집했지만 그 자료가 partial이라 intake에 없을 때도(manifest body_link_docs) 처리된 것으로 본다."""
    recs = sample_records()
    vague = next(r for r in recs if r["publisher"] == "Vague Co")
    pkg = make_package(tmp_path, recs)
    client = FakeClient()
    assert ext_pipe(tmp_path, client).start(pkg) == 5
    make_package(tmp_path, recs, revision=2, mutate_manifest=lambda m: m.update(discovery={"supplement": {
        "targets": {vague["doc_id"]: {"body_link_docs": ["url1_partial"], "llm_docs": [], "searched_by": []}}}}))
    monkeypatch.setattr(Pipeline, "step_S3", lambda self: (_ for _ in ()).throw(Interrupted()))
    assert ext_pipe(tmp_path, client).resume() == 2
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert st["stage"] == "S3" and st["supplement"]["unhandled"] == []


def test_hold_note_kinds_and_only_undecided_is_supplement_target():
    """보류 종류(2026-12-07): U → 분야 판정 불가(보강 대상), 1 → 부분 관련, WATCH → 전이 사례(보강하지 않음)."""
    from internal import fit as f
    T = ["T1_CHIPMAKER", "T2_EQUIPMENT", "T3_SOLUTION", "T4_PHYSICAL_AI"]
    mk = lambda vals, route="REVIEW": {"fit": dict(zip(T, vals)), "route": route}
    assert f.hold_note(mk("U000")) == f.HOLD_UNDECIDED
    assert f.hold_note(mk("1000")) == f.HOLD_PARTIAL
    assert f.hold_note(mk("0000", "WATCH_TRANSFER")) == f.HOLD_TRANSFER
    assert f.hold_note(mk("0000")) == f.HOLD_UNDECIDED


def test_promote_partial_sends_competitor_and_event_items_to_scoring():
    from types import SimpleNamespace
    from internal import fit as f
    from internal.pipeline import Pipeline
    out = []
    obj = SimpleNamespace(
        cfg={"competitors": [{"name": "SK hynix", "aliases": ["SK하이닉스"]}], "partial_to_score_terms": ["SEMICON", "세미콘"],
             "own_company": {"name": "Samsung Electronics", "aliases": ["삼성전자"]}},
        records={"a": {"title": "SK하이닉스, 트리니티 팹 구축", "publisher": "서플"},
                 "b": {"title": "세미콘 코리아 2027 개최", "publisher": "SEMI"},
                 "c": {"title": "LG전자 스마트팩토리 확대", "publisher": "매일경제"},
                 "d": {"title": "SK하이닉스 휴머노이드", "publisher": "x"}},
        state={"fit": {"a": {"decision": "HOLD", "note": f.HOLD_PARTIAL}, "b": {"decision": "HOLD", "note": f.HOLD_PARTIAL},
                       "c": {"decision": "HOLD", "note": f.HOLD_PARTIAL}, "d": {"decision": "HOLD", "note": f.HOLD_TRANSFER}}},
        io=SimpleNamespace(write=out.append))
    assert Pipeline.promote_partial(obj) == 2
    st = obj.state["fit"]
    assert st["a"]["decision"] == st["b"]["decision"] == "ADVANCE" and "부분 관련 채점" in st["a"]["flags"]
    assert st["c"]["decision"] == "HOLD" and st["d"]["decision"] == "HOLD"     # 비경쟁사·전이 사례는 그대로
