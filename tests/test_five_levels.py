"""독자 가치 5단계 점검(설계서 9.6, 2026-12-09): S4 변화 근거(change), L4·L5 Insight 대상, Insight 생략, 적용 단계 경고."""
from internal import checks, draft as draftmod, events as ev_mod, review as rv
from internal.s7 import run_s7
from internal.llm import Judge
from internal.score import UNKNOWN, clean_change

from test_internal import CFG, FakeClient, articles_ctx, fill, sample_records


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


def test_level_notices_go_to_send_confirm_not_review2():
    arts = [{"slot": "core", "body": fill("본문", 100), "points": {"scope": "운영사 발표 기준이며 라인 수는 비공개다."},
             "watch": "", "watch_skip_reason": "뻔함: 요점 되풀이"},
            {"slot": "core", "body": "x", "points": {"scope": "두 팹에서 실증 중이다."}, "watch": "확산 여부를 지켜볼 필요가 있다."},
            {"slot": "brief", "body": "A사가 새 검사 장비를 양산 라인에 도입했다."}]
    notes = checks.level_notices({"articles": arts}, cfg={"core_min_count": 4})
    assert notes[0].startswith("핵심 2건") and len(notes) == 4
    assert "적용 단계" in notes[1] and "뻔함: 요점 되풀이" in notes[2] and "'지켜볼 필요'" in notes[3]
    assert checks.level_notices({"articles": arts[1:2]}, cfg={"core_min_count": 1})[0].endswith("'지켜볼 필요'")
    text = rv.render_review3("2026-W50", {"title": "t", "summary": "s", "summary_len": 1, "core": 2, "brief": 1, "body_len": 10,
                                          "body_max": 100, "sources": 1, "warnings": 0, "notices": notes})
    assert "[편집 알림] 4건" in text and " 1) 발송본 생성·확정 (권장)" in text       # 알림은 발송을 막지 않는다


def test_stock_phrases():
    core = {"slot": "core"}
    assert checks.stock_insight_hits(dict(core, watch="시사하는 바가 크다. 우리도 검토할 필요가 있다.")) == ["시사하는 바가 크", "검토할 필요가 있"]
    assert checks.stock_insight_hits(dict(core, watch="원인 추정까지 맡았다면 판정 전 후보 수와 판정 시간이 함께 공개되는지 확인할 만하다.")) == []
    assert checks.stock_insight_hits({"slot": "brief", "watch": "주목할 만하다"}) == []


def test_s7_rewrites_stock_insight_once_and_keeps_it_out_of_review2():
    draft, by_id, recs, d = articles_ctx(fill("챔버 매칭을 실증했다.", 500))
    draft["articles"][0].update(deck="Lam이 실증했다.", watch="향후 확산 여부를 지켜볼 필요가 있다.", key_figures=[], tags=[])
    seen = []

    def article(u):
        seen.append(u)
        return {"event_id": next(iter(by_id)), "title": "Lam 제목", "title_alternatives": ["가", "나"], "body": fill("챔버 매칭을 실증했다.", 500),
                "watch": "향후 확산 여부를 지켜볼 필요가 있다.", "key_figures": [], "evidence_ids": [f"{d}/P1"]}
    out, warns = run_s7(Judge(FakeClient({"s6_article": article})), draft, list(by_id.values()), recs, CFG, "정규호", {})
    assert len(seen) == 1 and "[Insight 상투 문구]" in seen[0]                      # 한 번만 다시 쓴다
    assert not [w for w in warns if "상투" in w["message"] or w["kind"] in ("적용 단계", "Insight 생략")]   # [E]에는 넣지 않는다
    assert any("상투 문구가 남음" in n for n in checks.level_notices(out, cfg=CFG))
