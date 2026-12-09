"""독자 가치 5단계 점검(설계서 9.6, 2026-12-09): S4 변화 근거(change), L4·L5 Insight 대상, Insight 생략, 적용 단계 경고."""
from internal import checks, draft as draftmod, events as ev_mod
from internal.llm import Judge
from internal.score import UNKNOWN, clean_change

from test_internal import CFG, FakeClient, fill, sample_records


def test_clean_change_fills_unknown_and_drops_empty():
    assert clean_change(None) is None
    assert clean_change({"before": " ", "role_change": "", "metric_change": UNKNOWN}) is None
    got = clean_change({"before": "엔지니어가 직접 순서를 정함", "role_change": "", "metric_change": "미확인"})
    assert got == {"before": "엔지니어가 직접 순서를 정함", "role_change": UNKNOWN, "metric_change": UNKNOWN}


def _core(i, mtc_area, target, change=True, total=80, competitor=""):
    return {"event_id": f"EVT-2026W50-0{i}", "slot": "core", "rank": i, "competitor": competitor,
            "score": {"total": total, "tiers": {"mtc_area": mtc_area, "mtc_target": target},
                      "change": {"before": "b", "role_change": UNKNOWN, "metric_change": UNKNOWN} if change else None}}


def test_insight_focus_prefers_change_then_mtc():
    evs = [_core(1, 30, 15, change=False), _core(2, 20, 10), _core(3, 30, 15), _core(4, 30, 10, competitor="SK"),
           _core(5, 10, 5), {"event_id": "EVT-2026W50-09", "slot": "brief", "rank": 9, "score": None}]
    ids = draftmod.insight_focus_ids(evs, {"insight_focus_max": 3})
    assert ids == {"EVT-2026W50-03", "EVT-2026W50-04", "EVT-2026W50-02"}     # 변화 근거 없는 01은 MTC가 높아도 뒤로
    assert draftmod.insight_focus_ids(evs[:2], {"insight_focus_max": 3}) == {"EVT-2026W50-01", "EVT-2026W50-02"}
    draftmod.mark_insight_focus(evs, {"insight_focus_max": 1})
    assert [e["insight_focus"] for e in evs] == [False, False, True, False, False, False]


def _event():
    recs = {r["doc_id"]: r for r in sample_records()}
    d = [r for r in sample_records() if r["publisher"] == "Lam Research"][0]["doc_id"]
    ev = ev_mod.new_event("EVT-2026W49-01", "event", [d], d, "Lam Research", "t", "가제목", "T2_EQUIPMENT")
    ev.update(slot="core", insight_focus=True,
              score={"tiers": {"specificity": 15, "evidence_level": 22}, "claim": "c", "maturity": "m", "fact": [],
                     "mtc_impact": "", "action_watch": "", "unresolved": [], "evidence": [],
                     "change": {"before": "엔지니어가 수동 정렬", "role_change": UNKNOWN, "metric_change": UNKNOWN}})
    return ev, recs, d


def test_article_input_carries_change_and_focus_and_allows_null_watch():
    ev, recs, d = _event()
    seen = []
    out = {"event_id": ev["event_id"], "title": "제목", "title_alternatives": ["가", "나"], "body": fill("본문", 450),
           "watch": None, "watch_skip_reason": "이전 방식과 적용 범위 비공개", "key_figures": [], "evidence_ids": [f"{d}/P1"]}

    def answer(u):
        seen.append(u)
        return out
    art, failed = draftmod.gen_article(Judge(FakeClient({"s6_article": answer})), ev, "core", recs, CFG)
    assert not failed and art["watch"] == "" and art["watch_skip_reason"] == "이전 방식과 적용 범위 비공개"
    assert '"Insight_시사점_실행_대상": true' in seen[0] and "엔지니어가 수동 정렬" in seen[0]


def test_level_warnings_stage_and_skipped_insight():
    arts = [{"slot": "core", "body": fill("본문", 100), "points": {"scope": "운영사 발표 기준이며 라인 수는 비공개다."},
             "watch": "", "watch_skip_reason": "비교 근거 없음"},
            {"slot": "core", "body": "x", "points": {"scope": "두 팹에서 실증 중이다."}, "watch": "볼 지점"},
            {"slot": "brief", "body": "A사가 새 검사 장비를 양산 라인에 도입했다."}]
    w = checks.level_warnings({"articles": arts}, {0: "핵심1", 1: "핵심2", 2: "단신1"})
    assert [(x["scope"], x["kind"]) for x in w] == [("핵심1", "적용 단계"), ("핵심1", "Insight 생략")]
    assert "비교 근거 없음" in w[1]["message"] and all(x["fix"] is None for x in w)
