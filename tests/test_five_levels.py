"""독자 가치 점검(설계서 9.6): S4 변화 근거(change), Insight 생략, Insight 편집 검토, 발송 확인 [편집 알림]."""
import json
import re

from internal import checks, draft as draftmod, events as ev_mod, review as rv
from internal.insight_review import review_insights
from internal.llm import Judge
from internal.score import UNKNOWN, clean_change

from test_internal import CFG, FakeClient, articles_ctx, fill, sample_records


def test_clean_change_fills_unknown_and_drops_empty():
    assert clean_change(None) is None
    assert clean_change({"before": " ", "role_change": "", "metric_change": UNKNOWN}) is None
    got = clean_change({"before": "엔지니어가 직접 순서를 정함", "role_change": "", "metric_change": "미확인"})
    assert got == {"before": "엔지니어가 직접 순서를 정함", "role_change": UNKNOWN, "metric_change": UNKNOWN}


def _event():
    recs = {r["doc_id"]: r for r in sample_records()}
    d = [r for r in sample_records() if r["publisher"] == "Lam Research"][0]["doc_id"]
    ev = ev_mod.new_event("EVT-2026W49-01", "event", [d], d, "Lam Research", "t", "가제목", "T2_EQUIPMENT")
    ev.update(slot="core",
              score={"tiers": {"specificity": 15, "evidence_level": 22}, "claim": "c", "maturity": "m", "fact": [],
                     "mtc_impact": "", "action_watch": "", "unresolved": [], "evidence": [],
                     "change": {"before": "엔지니어가 수동 정렬", "role_change": UNKNOWN, "metric_change": UNKNOWN}})
    return ev, recs, d


def test_article_input_carries_change_and_allows_null_watch():
    ev, recs, d = _event()
    seen = []
    out = {"event_id": ev["event_id"], "title": "제목", "title_alternatives": ["가", "나"], "body": fill("본문", 450),
           "watch": None, "watch_skip_reason": "뻔함: 요점 되풀이", "key_figures": [], "evidence_ids": [f"{d}/P1"]}

    def answer(u):
        seen.append(u)
        return out
    art, failed = draftmod.gen_article(Judge(FakeClient({"s6_article": answer})), ev, "core", recs, CFG)
    assert not failed and art["watch"] == "" and art["watch_skip_reason"] == "뻔함: 요점 되풀이"
    assert "엔지니어가 수동 정렬" in seen[0] and "Insight_시사점" not in seen[0]       # 대상 선정(상한)은 없다


def _two_core():
    draft, by_id, recs, d = articles_ctx(fill("챔버 매칭을 실증했다.", 500))
    a = draft["articles"][0]
    a.update(deck="Lam이 실증했다.", watch="향후 확산 여부를 지켜볼 필요가 있다.", key_figures=[], tags=[])
    b = dict(a, watch="", watch_skip_reason="이전 방식 비공개")
    draft["articles"].append(b)
    return draft, by_id, recs, d


def _review(items):
    def answer(u):
        refs = json.loads(re.search(r"\[작성 지침\]\n(\{.*\})", u).group(1))["검토_대상"]
        assert refs == ["a1", "a2"] and "[기사 a1]" in u and "<source" in u
        return {"items": items}
    return FakeClient({"s6_insight_review": answer})


def test_insight_review_rewrite_add_drop_and_checks():
    draft, by_id, recs, d = _two_core()
    c = _review([{"ref": "a1", "verdict": "rewrite", "watch": "정렬을 사람이 맡던 단계가 줄면 판정 기준을 누가 정하는지가 다음 쟁점이 될 수 있다.",
                  "reason": "뻔한 문장을 발전 방향으로"},
                 {"ref": "a2", "verdict": "add", "watch": "챔버 매칭이 99.9% 맞는다면 남는 일은 무엇일까.", "reason": "새 해석"}])
    st = review_insights(Judge(c), draft, list(by_id.values()), recs, CFG)
    a1, a2 = draft["articles"]
    assert st["changed"] == 1 and a1["watch"].startswith("정렬을") and a1["insight_review"]["verdict"] == "rewrite"
    assert st["rejected"] == [("a2", "근거에 없는 숫자")] and a2["watch"] == ""           # 근거에 없는 수치 → 원래대로
    draft, by_id, recs, d = _two_core()
    c = _review([{"ref": "a1", "verdict": "drop", "watch": None, "reason": "어느 기사에나 붙는 말"},
                 {"ref": "a2", "verdict": "keep", "watch": None, "reason": "-"}])
    st = review_insights(Judge(c), draft, list(by_id.values()), recs, CFG)
    assert st["dropped"] == 1 and draft["articles"][0]["watch"] == ""
    assert draft["articles"][0]["watch_skip_reason"] == "편집 검토: 어느 기사에나 붙는 말"
    notes = checks.level_notices(draft, cfg={"core_min_count": 0})
    assert any("Insight 생략: 편집 검토: 어느 기사에나 붙는 말" in n for n in notes)


def test_insight_review_off_or_bad_answer_keeps_draft():
    draft, by_id, recs, d = _two_core()
    before = json.dumps(draft, ensure_ascii=False)
    st = review_insights(Judge(FakeClient()), draft, list(by_id.values()), recs, dict(CFG, insight_review=False))
    assert st["changed"] == 0 and json.dumps(draft, ensure_ascii=False) == before
    bad = _review([{"ref": "a1", "verdict": "keep", "watch": None, "reason": "-"}])         # a2 누락 → 두 번 실패
    st = review_insights(Judge(bad), draft, list(by_id.values()), recs, CFG)
    assert st["failed"] and json.dumps(draft, ensure_ascii=False) == before


def test_level_notices_go_to_send_confirm_not_review2():
    arts = [{"slot": "core", "body": fill("본문", 100), "points": {"scope": "운영사 발표 기준이며 라인 수는 비공개다."},
             "watch": "", "watch_skip_reason": "뻔함: 요점 되풀이"},
            {"slot": "core", "body": "x", "points": {"scope": "두 팹에서 실증 중이다."}, "watch": "새 해석",
             "insight_review": {"verdict": "rewrite", "reason": "같은 틀 반복"}},
            {"slot": "brief", "body": "A사가 새 검사 장비를 양산 라인에 도입했다."}]
    notes = checks.level_notices({"articles": arts}, cfg={"core_min_count": 4})
    assert notes[0].startswith("핵심 2건") and len(notes) == 4
    assert "적용 단계" in notes[1] and "뻔함: 요점 되풀이" in notes[2] and "다시 씀: 같은 틀 반복" in notes[3]
    text = rv.render_review3("2026-W50", {"title": "t", "summary": "s", "summary_len": 1, "core": 2, "brief": 1, "body_len": 10,
                                          "body_max": 100, "sources": 1, "warnings": 0, "notices": notes})
    assert "[편집 알림] 4건" in text and " 1) 발송본 생성·확정 (권장)" in text       # 알림은 발송을 막지 않는다
    draft, by_id, recs, d = articles_ctx(fill("챔버 매칭", 500))
    draft["articles"][0].update(watch="", watch_skip_reason="x", key_figures=[], tags=[])
    assert not [w for w in checks.soft_warnings(draft, by_id, recs, CFG, "정규호") if w["kind"] in ("적용 단계", "Insight 생략")]


def test_pipeline_runs_insight_review_once_before_humanize(tmp_path):
    from test_internal import WEEK, make_pipeline
    pipe, client, io, pkg = make_pipeline(tmp_path, inputs=["1"])
    pipe.start(pkg)
    steps = client.steps()
    assert steps.count("s6_insight_review") == 1 and steps.index("s6_insight_review") < steps.index("s6_humanize")
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert st["insight_review"]["asked"] >= 1 and "Insight 편집 검토:" in io.text
