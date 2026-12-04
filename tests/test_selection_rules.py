"""편성 규칙 개편(2026-12-01, config_version 12): 주체 별칭, 경쟁사 최소 핵심 채우기, 동점 정렬,
검토 요청 ① 필요할 때만 묻기, S5R 재채점 확인, 편성 수정 이력."""
import copy
import json

from internal import review as rv, select as sel
from internal.pipeline import ConsoleIO, Pipeline
from internal.llm import Judge
from internal import settings as settings_mod

from test_internal import CFG, WEEK, FakeClient, make_package, mk, sample_records, slots


def comp(ev, subject):
    ev["subject"] = subject
    return ev


def _core(evs):
    return [e["event_id"] for e in sorted(evs, key=lambda e: e["rank"] or 99) if e["slot"] == "core"]


# 1-1 같은 주체: 별칭은 한 주체 ---------------------------------------------------------

def test_same_subject_limit_counts_aliases_as_one_subject():
    evs = [mk("a", 95), mk("b", 94), mk("c", 93), mk("d", 92)]
    for e, s in zip(evs[:3], ["SK hynix", "SK하이닉스", "하이닉스 이천 팹"]):
        e["subject"] = s
    sel.select(evs, dict(CFG, same_subject_max=2))
    assert slots(evs)["c"][0] == "out" and evs[2]["note"] == "같은 주체 한도"           # 표기가 달라도 같은 회사 3건째는 뺀다
    key = lambda s: sel.subject_key({"subject": s, "event_id": "x"}, CFG)
    assert key("TSMC") == key("台積電") == key("Taiwan Semiconductor")                # 경쟁사 목록 별칭
    assert key("Samsung Electronics") == key("삼성전자")                              # checks.CO_ALIASES(경쟁사 목록 밖)
    assert key("Lam Research") == key("램리서치") and key("Lam Research") != key("Applied Materials")
    assert key("예시반도체") != key("다른반도체")                                      # 묶음에 없으면 정규화한 주체 그대로
    assert sel.subject_key({"subject": "", "competitor": "Micron", "event_id": "x"}, CFG) == key("마이크론")


# 1-2 최소 핵심 채우기: 경쟁사 먼저, 점수 하한 없음(제조 AI 무관 소식은 제외) ---------------------------

def test_core_fill_takes_competitor_first_even_with_low_score():
    evs = [mk("a", 95), mk("b", 90), mk("c", 85), mk("x", 75), mk("y", 72), comp(mk("k", 50), "Micron")]
    sel.select(evs, CFG)
    s = slots(evs)
    assert _core(evs) == ["a", "b", "c", "k"] and s["x"][0] == "brief" and s["y"][0] == "brief"   # 50점 경쟁사가 75점보다 먼저
    k = next(e for e in evs if e["event_id"] == "k")
    assert "경쟁사 채움" in k["flags"] and k["note"] == ""


def test_core_fill_skips_competitor_unrelated_to_manufacturing_ai_and_respects_floor():
    evs = [mk("a", 95), mk("b", 90), comp(mk("k", 60, fab=10, cap="brief"), "Micron"), mk("x", 75), mk("y", 70)]
    sel.select(evs, CFG)
    assert _core(evs) == ["a", "b", "x", "y"] and slots(evs)["k"][0] == "brief"        # 산업 배경(상한 단신)은 채우지 않는다
    evs = [mk("a", 95), comp(mk("k", 49), "Micron"), mk("x", 75)]
    sel.select(evs, dict(CFG, competitor_fill_min_score=60))
    assert _core(evs) == ["a", "x"] and slots(evs)["k"][0] == "out" and evs[1]["note"].startswith("점수 미달")
    evs = [mk("a", 95), mk("b", 94), mk("c", 93), mk("d", 92), comp(mk("k", 49), "Micron")]
    sel.select(evs, CFG)
    assert slots(evs)["k"][0] == "out"                                                  # 핵심 4건이 차 있으면 채우기는 없다


# 1-3·1-4 정렬: 총점 → MTC 연관성 → 경쟁사 → 근거 → 변화 → 근거 자료 수 → 최신 발행 -----------------

def test_order_mtc_relevance_before_competitor():
    evs = [comp(mk("k", 80, fab=20, evi=30), "Micron"), mk("m", 80, fab=30, evi=20)]
    assert [e["event_id"] for e in sel.sort_candidates(evs)] == ["m", "k"]
    evs = [mk("m", 80), comp(mk("k", 80), "Micron")]
    assert [e["event_id"] for e in sel.sort_candidates(evs)] == ["k", "m"]             # MTC 연관성까지 같으면 경쟁사 먼저


def test_tie_break_more_sources_then_latest_publication():
    a, b = mk("a", 80), mk("b", 80)
    b["doc_ids"] = ["b", "b2"]
    assert [e["event_id"] for e in sel.sort_candidates([a, b])] == ["b", "a"]           # 여러 매체가 다룬 사건 먼저
    recs = {"a": {"published_date": "2026-11-24"}, "b": {"published_date": "2026-11-26"},
            "c": {"published_at": "2026-11-26T09:00:00+09:00"}}
    a, b, c = mk("a", 80), mk("b", 80), mk("c", 80)
    assert [e["event_id"] for e in sel.sort_candidates([a, b, c], recs)] == ["c", "b", "a"]   # 최신 발행 먼저
    evs = [mk("a", 70), mk("b", 70)]
    sel.select(evs, dict(CFG, core_min_count=0, brief_max=1), {"a": {"published_date": "2026-11-24"},
                                                               "b": {"published_date": "2026-11-26"}})
    assert slots(evs)["b"] == ("brief", 1) and slots(evs)["a"][0] == "out"
    assert not any("동점" in e["flags"] for e in evs)                                   # 발행 시각으로 갈렸으면 동점이 아니다


def test_brief_background_max_is_config():
    evs = [mk("a", 88), mk("b", 85), mk("d", 70, fab=10, cap="brief"), mk("e", 68, fab=10, cap="brief")]
    sel.select(evs, dict(CFG, brief_background_max=2))
    assert slots(evs)["d"][0] == "brief" and slots(evs)["e"][0] == "brief"
    evs = [mk("a", 88), mk("b", 85), mk("d", 70, fab=10, cap="brief"), mk("e", 68, fab=10, cap="brief")]
    sel.select(evs, CFG)
    assert slots(evs)["e"][0] == "out" and evs[3]["note"] == "편성 한도 초과(산업 배경은 1건)"


# 2-1 검토 요청 ①: 필요할 때만 묻기 -------------------------------------------------------

def test_review1_reasons_hold_duplicate_and_boundary_tie():
    evs = [mk("a", 88), mk("b", 85)]
    sel.select(evs, CFG)
    assert rv.review1_reasons(evs) == []
    h = mk("h", 0)
    h.update(status="HOLD", score=None, cap=None, note="근거 미확인")
    evs = [mk("a", 88), mk("b", 85), h]
    sel.select(evs, CFG)
    evs[1]["flags"].append("중복 의심")
    r = rv.review1_reasons(evs)
    assert any(x.startswith("보류 사건 1건(H1 근거 미확인)") for x in r) and any(x.startswith("중복 의심 2번") for x in r)
    evs = [mk("a", 70), mk("b", 70)]                       # 모든 정렬 키가 같고 지면이 갈림(단신 1건 한도)
    sel.select(evs, dict(CFG, core_min_count=0, brief_max=1))
    r = rv.review1_reasons(evs)
    assert len(r) == 1 and r[0].startswith("경계 동점 1(단신), X(제외)")


def test_reason_suffix_is_kept_out_of_parsing():
    assert rv.parse_review1("2) 1↔2 #경쟁사 우선")["ops"] == [("swap", "1", "2")]
    assert rv.parse_review1("1 #그대로")["approve"] is True
    assert rv.parse_choice("2 #근거가 매체 보도뿐") == 2
    assert rv.split_reason("2) 3=핵심  # 독자 관심  ") == ("2) 3=핵심", "독자 관심")
    assert rv.split_reason("1") == ("1", "")


def pipe(tmp, client, answers=(), **cfg):
    p = Pipeline(settings_mod.load(data_root=tmp), Judge(client), ConsoleIO(list(answers), interactive=False))
    p.cfg.update(cfg)
    return p


def no_hold_records():
    return [r for r in sample_records() if r["publisher"] != "Vague Co"]       # 1단계 보류 자료를 뺀다


def edits(tmp):
    p = tmp / "log" / "selection-edits.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def state(tmp):
    return json.loads((tmp / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))


def test_review1_auto_approved_when_nothing_needs_a_person(tmp_path, capsys):
    pkg = make_package(tmp_path, no_hold_records())
    assert pipe(tmp_path, FakeClient()).start(pkg) == 4                 # 검토 요청 ②에서 멈춤(①은 묻지 않음)
    out = capsys.readouterr().out
    assert "검토 요청 ① 선정 · 2026-W49 — 자동 승인" in out and "응답:\n" not in out.split("검토 요청 ②")[0]
    st = state(tmp_path)
    assert st["stage"] == "R2" and st["metrics"]["r1"]["auto_approved"] == 1 and st["metrics"]["rescore"]["crossed"] == 0
    e = edits(tmp_path)
    assert [x["action"] for x in e] == ["auto_approve"] and e[0]["review"] == "R1" and e[0]["published"] == 3
    log = [json.loads(l) for l in (tmp_path / "review" / f"{WEEK}-review-log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(r["kind"] == "skipped" and r["review"] == "R1" for r in log)


def test_review1_always_setting_still_asks(tmp_path, capsys):
    pkg = make_package(tmp_path, no_hold_records())
    assert pipe(tmp_path, FakeClient(), review1_ask="always").start(pkg) == 4
    assert state(tmp_path)["stage"] == "R1" and "━━ 검토 요청 ① 선정 · 2026-W49 ━━" in capsys.readouterr().out


def test_review1_edits_are_logged_with_reason(tmp_path):
    pkg = make_package(tmp_path, sample_records())                     # 보류 자료가 있어 ①을 묻는다
    assert pipe(tmp_path, FakeClient(), ["2) 1↔2, 3=빼기 #독자 관심이 큰 순서"]).start(pkg) == 4
    e = edits(tmp_path)
    assert {x["action"] for x in e} == {"reorder", "drop"} and all(x["reason"] == "독자 관심이 큰 순서" for x in e)
    drop = next(x for x in e if x["action"] == "drop")
    assert (drop["before_slot"], drop["after_slot"], drop["auto_slot"]) == ("brief", "out", "brief") and drop["score"] == 57
    assert drop["subject"] == "Foundry Co" and drop["sources"] == 1 and "score_tiers" in drop


# 2-2 재채점 확인: 핵심↔단신 경계를 넘을 때만 묻는다 ---------------------------------------------

def test_rescore_crossings_only_flags_core_brief_boundary():
    evs = [mk("a", 95), mk("b", 90), mk("c", 85), mk("d", 84), mk("e", 81), mk("f", 60)]
    sel.select(evs, CFG)
    assert _core(evs) == ["a", "b", "c", "d", "e"]
    alt_e, alt_a, alt_f = (copy.deepcopy(next(x for x in evs if x["event_id"] == i)) for i in "eaf")
    alt_e["score"]["total"], alt_a["score"]["total"], alt_f["score"]["total"] = 70, 94, 40
    items = {i["event_id"]: i for i in sel.rescore_crossings(evs, {"e": alt_e, "a": alt_a, "f": alt_f, "b": None}, CFG)}
    assert items["e"]["crossed"] and (items["e"]["slot"], items["e"]["alt_slot"]) == ("core", "brief")
    assert not items["a"]["crossed"] and not items["f"]["crossed"] and items["f"]["alt_slot"] == "out"   # 단신→제외는 묻지 않는다
    assert items["b"]["alt_status"] == "FAILED" and not items["b"]["crossed"]
    assert _core(evs) == ["a", "b", "c", "d", "e"]                                                       # 원래 편성은 그대로


def rescore_client():
    """확인 채점에서만 예시반도체의 적용 영역을 10(산업 배경 → 상한 단신)으로 낮춰 핵심→단신 경계를 넘게 한다."""
    c = FakeClient()
    base = c.r_s4_score

    def s4(user):
        out = base(user)
        if "[확인 채점]" in user and '"subject": "예시반도체"' in user:
            out["score_tiers"]["mtc_area"] = {"tier": 10, "reason": "팹 운영 판단과의 연결이 약함"}
        return out
    c.overrides["s4_score"] = s4
    return c


def test_rescore_crossing_asks_editor_with_summary_and_applies_answer(tmp_path, capsys):
    pkg = make_package(tmp_path, no_hold_records())
    client = rescore_client()
    assert pipe(tmp_path, client).start(pkg) == 4
    out = capsys.readouterr().out
    assert "━━ 재채점 확인 ━━ 2번 · 자동 편성 핵심 → 다시 채점하면 단신" in out
    assert "대표 주장: 예시반도체 대표 주장" in out and "MTC 영향: 영향" in out and "점수: 1차 82" in out and "재채점 62" in out
    assert "MTC 연관성·적용 영역 30→10" in out and "게재 상한: 1차 핵심 가능 → 재채점 단신까지(산업 배경)" in out and "1) 핵심 (자동 편성)   2) 단신" in out
    assert state(tmp_path)["stage"] == "S5R"
    rescored = [u for n, u in client.calls if n == "s4_score" and "[확인 채점]" in u]
    assert len(rescored) == 3                                                    # 편성된 사건 3건을 다시 채점
    assert pipe(tmp_path, client, ["2 #근거가 회사 발표뿐"]).resume() == 4          # 답한 뒤 ①은 자동 승인, ②에서 멈춤
    st = state(tmp_path)
    ev = next(e for e in st["events"] if e["subject"] == "예시반도체")
    assert ev["slot"] == "brief" and "재채점 확인" in ev["flags"] and "재채점 차이" not in ev["flags"]
    assert ev["score"]["total"] == 82 and st["metrics"]["rescore"] == {"checked": 3, "crossed": 1}
    assert [e["slot"] for e in sorted([e for e in st["events"] if e["rank"]], key=lambda e: e["rank"])] == ["core", "brief", "brief"]
    d = [x for x in edits(tmp_path) if x["action"] == "rescore_decision"]
    assert len(d) == 1 and (d[0]["auto_slot"], d[0]["alt_slot"], d[0]["chosen"]) == ("core", "brief", "brief")
    assert d[0]["reason"] == "근거가 회사 발표뿐" and (d[0]["total"], d[0]["alt_total"]) == (82, 62)


def test_rescore_check_can_be_turned_off(tmp_path):
    pkg = make_package(tmp_path, no_hold_records())
    client = rescore_client()
    assert pipe(tmp_path, client, rescore_check=False).start(pkg) == 4
    assert not any("[확인 채점]" in u for n, u in client.calls) and state(tmp_path)["stage"] == "R2"


def test_auto_approval_shows_only_to_editor_not_in_newsletter(tmp_path, capsys):
    """자동 승인 편성표는 실행 화면(편집자)에만 나오고 소식지 HTML·텍스트본·메일 초안에는 들어가지 않는다."""
    pkg = make_package(tmp_path, no_hold_records())
    assert pipe(tmp_path, FakeClient(), ["승인", "1"]).start(pkg) == 0
    assert "검토 요청 ① 선정 · 2026-W49 — 자동 승인" in capsys.readouterr().out
    out = tmp_path / "out_internal" / WEEK
    texts = [p.read_text(encoding="utf-8", errors="ignore") for p in out.iterdir() if p.suffix in (".html", ".txt", ".eml")]
    assert len(texts) >= 3
    for t in texts:
        assert not any(w in t for w in ("자동 승인", "자동 편성", "검토 요청", "재채점", "편성표"))


def boundary_client():
    """확인 채점에서만 Foundry 사건(1차 57점)의 지표를 올려, 게재 하한(60) 아래로 빠졌던 사건이 다시 채점하면 게재되게 한다."""
    c = FakeClient()
    base = c.r_s4_score

    def s4(user):
        out = base(user)
        if "[확인 채점]" in user and '"subject": "Foundry Co"' in user:
            out["score_tiers"]["mtc_area"] = {"tier": 30, "reason": "팹 수율 분석에 직접 연결"}
            out["score_tiers"]["evidence_level"] = {"tier": 30, "reason": "회사 공식 발표의 운영 수치"}
        return out
    c.overrides["s4_score"] = s4
    return c


def test_rescore_reaches_unpublished_events_just_below_the_floor(tmp_path, capsys):
    """P1(2026-12-05): S5R이 게재 하한 바로 아래 미게재 사건도 다시 채점한다. 다시 채점하면 게재되는 사건만 묻고, '게재하지 않음'을 고를 수 있다."""
    pkg = make_package(tmp_path, no_hold_records())
    client = boundary_client()
    assert pipe(tmp_path, client, brief_min_score=60).start(pkg) == 4
    out = capsys.readouterr().out
    assert "경계 아래 미게재 1건 포함" in out
    assert "자동 편성 제외 → 다시 채점하면" in out and "3) 게재하지 않음 (자동 편성)" in out
    assert "1차 편성에서 빠진 이유: 점수 미달(57<60)" in out
    assert pipe(tmp_path, client, ["2 #공식 운영 수치 확인"], brief_min_score=60).resume() == 4
    ev = next(e for e in state(tmp_path)["events"] if e["subject"] == "Foundry Co")
    assert ev["slot"] == "brief" and ev["note"].startswith("재채점 확인으로 게재")
    d = [x for x in edits(tmp_path) if x["action"] == "rescore_decision"]
    assert d[0]["auto_slot"] == "out" and d[0]["chosen"] == "brief" and d[0]["reason"] == "공식 운영 수치 확인"


def test_rescore_out_kept_out_when_not_asked_and_flagged(tmp_path, capsys):
    pkg = make_package(tmp_path, no_hold_records())
    assert pipe(tmp_path, boundary_client(), brief_min_score=60, rescore_ask=False).start(pkg) == 4
    ev = next(e for e in state(tmp_path)["events"] if e["subject"] == "Foundry Co")
    assert ev["slot"] == "out" and "재채점 시 게재" in ev["flags"]
    assert "검토 ②의 '누락 점검'에 남깁니다" in capsys.readouterr().out


def test_rescore_out_margin_negative_turns_off(tmp_path):
    pkg = make_package(tmp_path, no_hold_records())
    client = boundary_client()
    assert pipe(tmp_path, client, brief_min_score=60, rescore_out_margin=-1).start(pkg) == 4
    rescored = [u for n, u in client.calls if n == "s4_score" and "[확인 채점]" in u]
    assert len(rescored) == 2                      # 편성된 2건만


def test_trace_csv_and_missing_check_in_review2(tmp_path, capsys):
    """P1 누락 추적: 자료마다 단계·사유가 trace.csv에 남고, 중요 후보 누락이 검토 ②의 'M 누락 점검'에 보인다(사외 설정에서도)."""
    import csv
    drops = [{"doc_id": "url1_" + "f" * 64, "url": "https://tsmc.example.com/news/1", "title": "TSMC fab AI rollout",
              "publisher": "TSMC", "status": "partial", "reason_codes": ["FETCH_FAILED"], "why": ["경쟁사 TSMC"],
              "routes": ["llm_search:gpt"]}]
    pkg = make_package(tmp_path, no_hold_records(), mutate_manifest=lambda m: m.update(discovery={"dropouts": drops}))
    assert pipe(tmp_path, boundary_client(), brief_min_score=60, rescore_ask=False).start(pkg) == 4
    out = capsys.readouterr().out
    m = out.split("[M 누락 점검]", 1)[1].split("[선택]", 1)[0]
    assert "중요 후보 2건" in m and "[수집 실패] TSMC fab AI rollout" in m and "[경계 아래(더 볼 거리)]" in m
    rows = list(csv.DictReader(open(tmp_path / "review" / f"{WEEK}-trace.csv", encoding="utf-8-sig")))
    by = {r["title"]: r for r in rows}
    assert by["TSMC fab AI rollout"]["outcome"] == "미반입" and by["TSMC fab AI rollout"]["drop_stage"] == "수집"
    syn = next(r for r in rows if r["publisher"].startswith("Synopsys"))
    assert syn["fit"] == "EXCLUDE" and syn["drop_stage"] == "1단계" and "DESIGN_ONLY" in syn["drop_reason"]
    assert {r["outcome"] for r in rows} >= {"핵심", "미반입", "더 볼 거리"}
    assert state(tmp_path)["metrics"]["trace"]["missing"] == 2
