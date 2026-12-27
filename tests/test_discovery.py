"""탐색 완료 검사(설계서 4.5.1): 모델 × 주제 작업별 상태, 재조사 완료 판정, package·send 차단과 운영자 승인,
순회 결과를 프롬프트에 넘기기."""
import json
import os
import time
from datetime import datetime

import pytest

from collector import discovery
from collector.candidates import load_candidate_files, render_prompt
from collector.pipeline import package, run
from collector.ref import KST, weekly_window
from collector.settings import file_name
from tests.test_collector import WEEK, llm_files, make_settings, site  # noqa: F401  (site는 fixture)


def _write(d, name, obj):
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _status(tmp_path, name, obj):
    d = tmp_path / name.replace(".", "_")
    _write(d, name, obj)
    _, logs = load_candidate_files(d)
    return discovery.task_status(logs[0])[0]


def test_task_status_cases(tmp_path):
    assert discovery.task_status(None)[0] == "not_run"
    assert _status(tmp_path, "gpt-T1.json", '{"candidates": [{"url": "https://a.example/x"') == "failed"      # 잘린 답
    assert _status(tmp_path, "gpt-T2.json", {"candidates": [{"url": "https://a.example/x"}]}) == "complete"
    assert _status(tmp_path, "gpt-T3.json", {"candidates": []}) == "failed"                                # 근거 없는 0건
    assert _status(tmp_path, "gpt-T4.json", {"candidates": [], "searched": ["fab AI 2026-11"]}) == "searched_zero"
    assert _status(tmp_path, "gpt-B.json", {"candidates": [], "searched": []}) == "failed"
    assert _status(tmp_path, "claude-T1.json", {"candidates": [], "coverage": [{"company": "TSMC", "checked": ["newsroom"]}]}) \
        == "failed"
    assert _status(tmp_path, "gemini-T1.json", {"candidates": [{"url": "not a url"}]}) == "failed"           # 전부 형식 오류
    assert _status(tmp_path, "gemini-T2.json", {"candidates": {"url": "https://a.example"}}) == "failed"     # 배열 아님


def test_stale_result_is_not_complete():
    log = {"file": "gpt-T2.json", "valid": 3, "error": None}
    entry = {"generated_at": datetime(2026, 12, 7, 9, 0, tzinfo=KST).isoformat()}
    before = datetime(2026, 12, 7, 8, 0, tzinfo=KST).timestamp()
    after = datetime(2026, 12, 7, 10, 0, tzinfo=KST).timestamp()
    assert discovery.task_status(log, entry, before)[0] == "stale"
    assert discovery.task_status(log, entry, after)[0] == "complete"


def test_only_t2_from_three_models_leaves_twelve_tasks_missing(site, tmp_path):
    """W50 사례: 세 모델이 T2만 제출하면 이전에는 경고가 없었다. 이제 작업 12개가 미완료로 잡히고 package가 멈춘다."""
    base, tmp = site
    st = make_settings(tmp, base)
    for a in ("claude", "gpt", "gemini"):
        llm_files(st, base, a)
    docs, _ = run(st, WEEK, force=True, log=lambda *a: None, skip_registry=True)
    rev = docs["merged"]["revision"]
    res = discovery.load(st, WEEK, rev)
    assert res["ok"] is False and len(res["missing"]) == 15
    assert "gpt-T1" in res["missing"] and "claude-T2" in res["missing"]
    report = (st.out_dir(WEEK) / file_name(WEEK, "report", rev, "md")).read_text(encoding="utf-8")
    assert "탐색 완료 검사" in report and "미실행" in report

    with pytest.raises(SystemExit) as e:
        package(st, WEEK)
    assert "탐색 완료 검사" in str(e.value)
    with pytest.raises(ValueError):
        discovery.record_approval(st, WEEK, rev, "  ", "op", res)

    files, _ = package(st, WEEK, "시험: 나머지 모델 답 없음", "op")
    ap = json.loads(discovery.approval_path(st, WEEK, rev).read_text(encoding="utf-8"))
    assert ap["reason"] == "시험: 나머지 모델 답 없음" and ap["approved_by"] == "op" and len(ap["missing"]) == 15
    mf = json.loads(files[3].read_text(encoding="utf-8"))
    assert mf["discovery"]["revision"] == rev and mf["discovery"]["ok"] is False
    assert mf["discovery"]["approval"]["reason"] == ap["reason"]


def _fill_all(st, base, resurvey_topics=()):
    d = st.candidates_dir(WEEK)
    for a in ("claude", "gpt", "gemini"):
        for t in ("T1", "T2", "T3", "T4", "B"):
            _write(d, f"{a}-{t}.json", {"candidates": [], "searched": [f"{t} 검색어"]})
        for t in resurvey_topics:
            _write(d, f"{a}-resurvey-{t}.json", {"candidates": [], "searched": [f"{t} 재조사 검색어"]})
    _write(d, "claude-T2.json", {"candidates": [{"url": f"{base}/news/a1"}]})
    for agent in ("claude", "gpt", "gemini"):
        for prefix in (["", "resurvey-"] if "T1" in resurvey_topics else [""]):
            _write(d, f"{agent}-{prefix}T1.json", {"candidates": [], "searched": ["newsroom"],
                "coverage": [{"company": c["name"], "checked": ["newsroom"]} for c in st.queries["competitors"]]})


def test_all_tasks_done_but_resurvey_required(site):
    """complete가 intake_min에 못 미치면 재조사가 필요하고, 요청한 주제마다 유효한 결과가 있어야 완료다."""
    base, tmp = site
    st = make_settings(tmp, base)
    _fill_all(st, base)
    docs, _ = run(st, WEEK, force=True, log=lambda *a: None, skip_registry=True)
    res = discovery.load(st, WEEK, docs["merged"]["revision"])
    assert res["missing"] == []
    assert res["resurvey"]["needed"] and not res["resurvey"]["done"]
    assert any(r["code"] == "INTAKE_MIN" for r in res["resurvey"]["reasons"])
    assert res["ok"] is False

    # 재조사 프롬프트를 만들고(매니페스트) 답을 받았지만 gpt의 T3가 잘렸다 → T3 미완료
    s, e = weekly_window(WEEK)
    for t in ("T1", "T2", "T3", "T4"):
        discovery.record_prompt(st, WEEK, f"resurvey-{t}.txt", f"재조사 {t}", "resurvey", t, s, e, 1,
                                now=datetime.fromtimestamp(time.time() - 60, KST))
    _fill_all(st, base, ("T1", "T2", "T3", "T4"))
    _write(st.candidates_dir(WEEK), "gpt-resurvey-T3.json", '{"candidates": [')
    docs, _ = run(st, WEEK, force=True, log=lambda *a: None, skip_registry=True)
    res = discovery.load(st, WEEK, docs["merged"]["revision"])
    assert res["resurvey"]["missing_topics"] == ["T3"] or "T3" not in res["resurvey"]["done_topics"]
    # 주제별 판정은 모든 필수 모델 기준: 한 모델이라도 잘리면 그 주제는 미완료로 본다
    assert res["ok"] is False


def test_resurvey_topic_done_needs_every_required_model(tmp_path):
    from collector.settings import load_settings  # noqa: F401
    tasks = [{"agent": a, "topic": "T3", "status": "complete" if a != "gpt" else "failed"} for a in ("claude", "gpt", "gemini")]
    assert discovery.topics_done(tasks, ["T3"]) == []
    tasks[1]["status"] = "searched_zero"
    assert discovery.topics_done(tasks, ["T3"]) == ["T3"]


def test_send_refuses_package_without_discovery_record(site, tmp_path):
    from collector import mailer
    base, tmp = site
    st = make_settings(tmp, base)
    _fill_all(st, base)
    docs, _ = run(st, WEEK, force=True, log=lambda *a: None, skip_registry=True)
    rev = docs["merged"]["revision"]
    files, _ = package(st, WEEK, "시험", "op")
    mf = json.loads(files[3].read_text(encoding="utf-8"))
    mf.pop("discovery")                                                   # 검사 도입 전 형식의 패키지
    files[3].write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
    cfgp = tmp / "mail.local.yaml"
    cfgp.write_text("smtp_host: h\nsmtp_port: 587\nsecurity: starttls\nusername: u@example.com\n"
                    "from_addr: u@example.com\nto_addrs: [a@example.com]\nmax_total_mb: 20\n", encoding="utf-8")
    with pytest.raises(mailer.MailError) as e:
        mailer.send(st, WEEK, cfgp, dry_run=True, out=lambda *a: None)
    assert "탐색 완료 검사" in str(e.value)


def test_prompt_lists_only_crawled_sources_that_covered_the_window(site):
    base, tmp = site
    st = make_settings(tmp, base)
    s, e = weekly_window(WEEK)
    ok = {"example-feed": {"id": "example-feed", "status": 200, "covers_start": True}}
    bad = {"example-feed": {"id": "example-feed", "status": 404, "note": "HTTP 404"}}
    short = {"example-feed": {"id": "example-feed", "status": 200, "covers_start": False, "oldest": "2026-11-27"}}
    p_ok = render_prompt(st, "T2", s, e, status=ok)
    p_bad = render_prompt(st, "T2", s, e, status=bad)
    p_short = render_prompt(st, "T2", s, e, status=short)
    p_none = render_prompt(st, "T2", s, e, status={})
    head = lambda p: p.split("Example Newsroom", 1)[0][-300:]          # noqa: E731
    assert "Example Newsroom" in p_ok and "순회 실패" not in p_ok
    assert "자동 순회 실패: HTTP 404" in p_bad and "직접 확인" in p_bad
    assert "가장 오래된 항목 2026-11-27" in p_short
    assert "이번 주 순회 결과 없음" in p_none
    assert head(p_ok) != head(p_bad)


def test_prompt_manifest_records_hash_and_window(tmp_path, site):
    base, tmp = site
    st = make_settings(tmp, base)
    s, e = weekly_window(WEEK, 2)
    a = discovery.record_prompt(st, WEEK, "T1.txt", "본문", "regular", "T1", s, e, 2)
    b = discovery.record_prompt(st, WEEK, "T1.txt", "본문", "regular", "T1", s, e, 2)
    assert a == b and a["weeks"] == 2 and a["window_start"] == s.isoformat() and len(a["sha256"]) == 64
    c = discovery.record_prompt(st, WEEK, "T1.txt", "바뀐 본문", "regular", "T1", s, e, 2)
    assert c["sha256"] != a["sha256"]
    assert os.path.exists(discovery.manifest_path(st, WEEK))


def test_dropouts_list_important_fetch_failures(site):
    """수집 실패 중 중요 후보(경쟁사·여러 경로·공식 채널)만 manifest로 넘긴다."""
    base, tmp = site
    st = make_settings(tmp, base)
    for a in ("claude", "gpt"):
        llm_files(st, base, a)                    # err500은 두 모델이 함께 찾았고 조회에 실패한다
    docs, _ = run(st, WEEK, force=True, log=lambda *a: None, skip_registry=True)
    res = discovery.load(st, WEEK, docs["merged"]["revision"])
    urls = {x["url"]: x for x in res["dropouts"]}
    hit = next(v for k, v in urls.items() if k.endswith("/news/err500"))
    assert hit["status"] == "partial" and "FETCH_FAILED" in hit["reason_codes"] and hit["why"][0].startswith("여러 경로")
    files, _ = package(st, WEEK, "시험", "op")
    mf = json.loads(files[3].read_text(encoding="utf-8"))
    assert any(x["url"].endswith("/news/err500") for x in mf["discovery"]["dropouts"])


def test_list_date_without_year_uses_nearest_past():
    from datetime import date
    from collector.registry import _list_date
    today = date(2026, 12, 5)
    assert _list_date("반도체 김건 기자 12-04 22:37", today) == "2026-12-04"
    assert _list_date("소재장비 12-30 09:00", today) == "2025-12-30"          # 오늘보다 뒤면 작년
    assert _list_date("2026.11.23", today) == "2026-11-23"
    assert _list_date("기자 이름만", today) is None


def test_capped_feed_is_a_resurvey_reason_and_prompt_priority(site):
    base, tmp = site
    st = make_settings(tmp, base)
    stats = {"registry": [{"id": "example-feed", "status": 200, "covers_start": True, "capped": True, "note": "상한 200건 도달"}],
             "llm_files": []}
    merged = {"summary": {"complete": 999}, "records": []}
    codes = [r["code"] for r in discovery.resurvey_reasons(st, merged, stats)]
    assert "FEED_CAPPED" in codes
    s, e = weekly_window(WEEK)
    p = render_prompt(st, "T2", s, e, status={"example-feed": {"id": "example-feed", "status": 200, "capped": True,
                                                               "note": "상한 200건 도달"}})
    assert "순회가 발행처 상한에 걸림" in p


def test_resurvey_includes_b(site):
    from collector import cli
    base, tmp = site
    make_settings(tmp, base)
    assert discovery.RESURVEY_TOPICS == ["T1", "T2", "T3", "T4", "B"]
    assert cli.main(["--root", str(tmp), "prompt", "--issue-week", WEEK, "--resurvey", "--no-registry"]) == 0
    assert (tmp / "work" / WEEK / "prompts" / "resurvey-B.txt").exists()


def test_partial_keeps_valid_and_reports_invalid_positions(tmp_path):
    items = [{"url": "https://example.org/a"}] + [{"url": "https://"}] * 19
    _write(tmp_path, "gpt-T2.json", {"candidates": items})
    from collector.candidates import load_candidate_files
    candidates, logs = load_candidate_files(tmp_path)
    assert len(candidates) == 1
    assert logs[0]["invalid_positions"] == list(range(2, 21))
    assert discovery.task_status(logs[0])[0] == "partial"
    assert "partial" not in discovery.DONE


def test_topup_prompt_narrows_window_and_files_stay_out_of_completion(tmp_path, site):
    """추가 조사(2026-12-13): 수집 뒤 기간만 찾는 프롬프트, 결과 파일 {agent}-topup-{T}.json은 후보로 들어가되 탐색 완료 검사에는 세지 않는다."""
    base, tmp = site
    st = make_settings(tmp, base)
    s, e = weekly_window(WEEK)
    since = datetime(e.year, e.month, e.day, tzinfo=KST).replace(day=e.day) - (e - s) / 7 * 2      # 기간 끝 이틀 전
    p = render_prompt(st, "T1", s, e, status={}, topup_since=since)
    assert f"[기간] {since.isoformat()} 이상 {e.isoformat()} 미만" in p and "추가 조사" in p
    d = tmp_path / "cand"
    _write(d, "gpt-topup-T1.json", {"candidates": [{"url": "https://a.example/new"}]})
    _write(d, "gpt-T1.json", {"candidates": [], "searched": ["q"]})
    cands, logs = load_candidate_files(d)
    top = next(c for c in cands if c["url"] == "https://a.example/new")
    assert top["discovery"]["query"].startswith("[추가 조사]") and top["prompt_topic"] == "T1"
    only = [lg for lg in logs if not lg.get("topup")]
    status = lambda ls: [(t["agent"], t["topic"], t["status"]) for t in discovery.evaluate_tasks(st, WEEK, ls, d)]   # noqa: E731
    assert status(logs) == status(only)                                        # 정규 작업 판정은 정규 파일로만


def test_company_name_in_coverage_matches_without_parentheses(tmp_path, site):
    """목록 이름 'Intel (Foundry)'를 모델이 'Intel Foundry'로 적어도 확인한 것으로 본다(W53에서 GPT가 누락으로 판정됨)."""
    base, tmp = site
    st = make_settings(tmp, base)
    names = [c["name"].replace("(", "").replace(")", "") for c in st.queries["competitors"]]
    log = {"agent": "gpt", "topic": "T1", "file": "gpt-T1.json", "valid": 1, "invalid": 0, "error": None,
           "coverage": [{"company": n, "checked": ["newsroom"]} for n in names]}
    st.queries["competitors"][0]["name"] = "Intel (Foundry)"
    log["coverage"][0]["company"] = "intel foundry"
    task = next(t for t in discovery.evaluate_tasks(st, WEEK, [log], tmp_path) if (t["agent"], t["topic"]) == ("gpt", "T1"))
    assert task["status"] == "complete" and not task["missing_companies"]
