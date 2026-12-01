"""사외 전체 진행 프로필(config.external.yaml, 설계서 9.12): 1단계 보류는 묻지 않기, 형식 자동 정정, 프로필 고정."""
import json

import pytest

from internal import fit as fit_mod, review as rv, score as sc_mod, select as sel, settings as settings_mod
from internal.cli import build_parser
from internal.llm import AutoJudgeFailed, Judge
from internal.pipeline import ConsoleIO, Pipeline
from internal import events as ev_mod

from test_internal import WEEK, FakeClient, make_package, sample_records


def test_profile_overlays_config_only_when_asked():
    base = settings_mod.load()
    ext = settings_mod.load(profile="external")
    assert base.profile is None and ext.profile == "external"
    assert (base.internal["review1_ask_stage1_hold"], base.internal["auto_fix_format"]) == (True, False)
    assert (ext.internal["review1_ask_stage1_hold"], ext.internal["auto_fix_format"]) == (False, True)
    assert ext.llm_cfg["backend"] == "file" and ext.llm_cfg["model"] == base.llm_cfg["model"]     # 중첩 설정은 키마다 덮어쓴다
    assert ext.internal["core_max"] == base.internal["core_max"] and "profile" not in ext.config
    with pytest.raises(ValueError):
        settings_mod.load(profile="nope")
    assert build_parser().parse_args(["run", "--package", "x", "--profile", "external"]).profile == "external"


def test_edit_log_dir_setting(tmp_path):
    s = settings_mod.load(data_root=tmp_path)
    assert s.edit_log_path == tmp_path / "log" / "selection-edits.jsonl"
    s.config["internal"]["edit_log_dir"] = "../axpi-editor-log/edits"
    assert s.edit_log_path == tmp_path / "../axpi-editor-log/edits/selection-edits.jsonl"


def pipe(tmp, client, answers=(), profile=None):
    return Pipeline(settings_mod.load(data_root=tmp, profile=profile), Judge(client), ConsoleIO(list(answers), interactive=False))


def test_stage1_hold_not_asked_in_external_profile(tmp_path, capsys):
    pkg = make_package(tmp_path, sample_records())          # 'Vague Co' 자료가 1단계 '분야 판정 불가'로 보류된다
    assert pipe(tmp_path, FakeClient(), profile="external").start(pkg) == 4
    out = capsys.readouterr().out
    assert "— 자동 승인" in out and "1단계 판정 보류 1건은 묻지 않았습니다" in out
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert st["stage"] == "R2" and st["profile"] == "external"
    assert any(e["kind"] == "hold_doc" and e["slot"] == "hold" and e["note"] == "분야 판정 불가" for e in st["events"])


def test_stage1_auto_judge_failure_is_still_asked():
    h = ev_mod.new_event("h", "hold_doc", ["d"], "d", "P", "t", "t", None)
    h.update(status="HOLD", slot="hold", note="자동 판정 실패")
    q = ev_mod.new_event("q", "hold_doc", ["e"], "e", "P", "t", "t", None)
    q.update(status="HOLD", slot="hold", note="분야 판정 불가")
    cfg = {"review1_ask_stage1_hold": False}
    assert [e["event_id"] for e in rv.quiet_holds([h, q], cfg)] == ["q"] and rv.quiet_holds([h, q], {}) == []
    r = rv.review1_reasons([h, q], None, cfg)
    assert len(r) == 1 and "보류 사건 1건(H1 자동 판정 실패)" in r[0]


def test_resume_refuses_other_profile(tmp_path, capsys):
    pkg = make_package(tmp_path, sample_records())
    assert pipe(tmp_path, FakeClient(), profile="external").start(pkg) == 4
    assert pipe(tmp_path, FakeClient()).resume() == 1
    assert "`--profile external`" in capsys.readouterr().out
    assert pipe(tmp_path, FakeClient(), ["승인"], profile="external").resume() == 4         # 같은 프로필이면 이어서 진행


# 형식 자동 정정 -------------------------------------------------------------------

def _recs():
    return {r["doc_id"]: r for r in sample_records()}


def _lam(recs):
    return next(r for r in recs.values() if r["publisher"] == "Lam Research")


def test_fit_autofix_drops_unknown_evidence_and_fixes_doc_id():
    recs = _recs()
    rec = _lam(recs)
    base = FakeClient()._fit

    def bad(user):
        out = base(user)
        out.update(doc_id="엉뚱한-id", evidence_ids=out["evidence_ids"] + [f"{rec['doc_id']}/P99"])
        return out
    c = FakeClient({"s2_fit": bad})
    out = fit_mod.classify_doc(Judge(c), rec, recs, auto_fix=True)
    assert out["decision"] == "ADVANCE" and "형식 자동 정정" in out["flags"] and c.steps() == ["s2_fit"]
    assert out["stage1"]["doc_id"] == rec["doc_id"] and out["stage1"]["evidence_ids"] == [f"{rec['doc_id']}/P1"]
    c = FakeClient({"s2_fit": bad, "s2_reclassify": bad})
    out = fit_mod.classify_doc(Judge(c), rec, recs)                          # 정정을 끄면 두 번 실패해 보류
    assert out["decision"] == "HOLD" and "자동 판정 실패" in out["flags"]


def test_fit_autofix_clears_u_evidence_and_stage2_only_code():
    rec = _lam(_recs())
    fix = fit_mod.autofix(rec, rec["body"]["lead_ids"])
    obj = {"doc_id": rec["doc_id"], "fit": {t: "U" for t in settings_mod.TOPICS}, "reasons": {},
           "evidence_ids": [f"{rec['doc_id']}/P1"], "route": "REVIEW", "exclusion_code": "NO_AI_OPS"}
    obj, notes = fix(obj)
    assert obj["evidence_ids"] == [] and obj["exclusion_code"] is None and len(notes) == 2
    obj, notes = fit_mod.autofix(rec, rec["body"]["lead_ids"], stage2=True)(dict(obj, exclusion_code="NO_AI_OPS"))
    assert obj["exclusion_code"] == "NO_AI_OPS" and notes == []                # 재분류에서는 쓸 수 있는 코드


def test_score_autofix_keeps_judgment_and_fixes_format():
    recs = _recs()
    d = _lam(recs)["doc_id"]
    ev = ev_mod.new_event("EVT-2026W49-01", "event", [d], d, "Lam Research", "고객 팹", "가제목", "T2_EQUIPMENT")
    ev["status"] = "PENDING"
    base = FakeClient().r_s4_score

    def bad(user):
        out = base(user)
        out["event_id"] = "EVT-엉뚱"
        out["score_tiers"]["evidence_level"]["tier"] = "22"
        out["evidence_ids"].append({"id": f"{d}/P99", "type": "실측"})
        return out
    c = FakeClient({"s4_score": bad})
    sc_mod.score_events(Judge(c), [ev], recs, {d: {"stage1": {}}}, {"auto_fix_format": True})
    assert ev["status"] == "PASS" and ev["score"]["total"] == 87 and "형식 자동 정정" in ev["flags"] and c.steps() == ["s4_score"]
    assert ev["score"]["evidence"] == [{"id": f"{d}/P1", "type": "실측"}]
    ev2 = ev_mod.new_event("EVT-2026W49-01", "event", [d], d, "Lam Research", "고객 팹", "가제목", "T2_EQUIPMENT")
    ev2["status"] = "PENDING"
    sc_mod.score_events(Judge(FakeClient({"s4_score": bad})), [ev2], recs, {d: {"stage1": {}}}, {})
    assert ev2["status"] == "HOLD" and "자동 판정 실패" in ev2["flags"]


def test_score_autofix_never_invents_evidence():
    recs = _recs()
    d = _lam(recs)["doc_id"]
    ev = ev_mod.new_event("EVT-2026W49-01", "event", [d], d, "Lam Research", "고객 팹", "가제목", "T2_EQUIPMENT")
    ev["status"] = "PENDING"
    base = FakeClient().r_s4_score

    def only_bad(user):
        out = base(user)
        out["evidence_ids"] = [{"id": f"{d}/P99", "type": "실측"}]
        return out
    sc_mod.score_events(Judge(FakeClient({"s4_score": only_bad})), [ev], recs, {d: {"stage1": {}}}, {"auto_fix_format": True})
    assert ev["status"] == "HOLD" and "자동 판정 실패" in ev["flags"]          # 근거가 모두 지워지면 검증에 걸린다


# 실행 환경 정하기(사내 PC인지 묻고, 답이 없으면 사외) -------------------------------------------

import argparse

from internal import cli
from test_internal import FakeIO


def _args(tmp, profile=None):
    ns = argparse.Namespace(data_root=str(tmp))
    if profile:
        ns.profile = profile
    return ns


def test_where_resolution_order(tmp_path, monkeypatch):
    monkeypatch.delenv("MTCAX_PROFILE", raising=False)
    assert cli.resolve_where(_args(tmp_path, "internal"), FakeIO([]))[0] == "internal"        # 1) --profile
    monkeypatch.setenv("MTCAX_PROFILE", "external")
    assert cli.resolve_where(_args(tmp_path), FakeIO([])) == ("external", "환경변수 MTCAX_PROFILE")   # 2) 환경변수
    monkeypatch.delenv("MTCAX_PROFILE")
    io = FakeIO(["엉뚱", "1"])                                                                 # 4) 질문(해석 불가면 다시)
    assert cli.resolve_where(_args(tmp_path), io) == ("internal", "방금 답(이 PC에 기억함)")
    assert any("이 PC는 사내 PC입니까?" in t for t in io.out) and any(t.startswith("오류:") for t in io.out)
    assert cli.remembered(str(tmp_path)) == "internal"
    assert cli.resolve_where(_args(tmp_path), FakeIO([]))[0] == "internal"                    # 3) 기억한 답이면 묻지 않는다


def test_where_defaults_to_external(tmp_path, monkeypatch):
    monkeypatch.delenv("MTCAX_PROFILE", raising=False)
    assert cli.resolve_where(_args(tmp_path), FakeIO([""]))[0] == "external"                  # Enter = 사외
    assert cli.remembered(str(tmp_path)) == "external"
    cli.local_path(str(tmp_path)).unlink()
    out = cli.resolve_where(_args(tmp_path), ConsoleIO(interactive=False))                    # 답할 사람이 없으면 사외, 기억하지 않음
    assert out == ("external", "답이 없어 기본값(사외)") and cli.remembered(str(tmp_path)) is None


def test_where_command(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MTCAX_PROFILE", raising=False)
    root = ["--data-root", str(tmp_path)]
    assert cli.main(root + ["where"]) == 0 and "아직 정하지 않았습니다" in capsys.readouterr().out
    assert cli.main(root + ["where", "--set", "internal"]) == 0 and cli.remembered(str(tmp_path)) == "internal"
    assert cli.main(root + ["where"]) == 0 and "사내 PC — 사내 프로세스" in capsys.readouterr().out
    assert cli.main(root + ["where", "--clear"]) == 0 and cli.remembered(str(tmp_path)) is None


def test_run_asks_then_resume_follows_started_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("MTCAX_PROFILE", raising=False)
    pkg = make_package(tmp_path, sample_records())
    root = ["--data-root", str(tmp_path)]
    io = FakeIO(["2"])                                         # 사외 → 1단계 보류는 묻지 않아 ②에서 멈춤
    assert cli.main(root + ["run", "--package", str(pkg)], judge=Judge(FakeClient()), io=io) == 2
    assert any("실행 환경: 사외 PC — 사외 전체 진행 (방금 답" in t for t in io.out)
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert st["profile"] == "external" and st["stage"] == "R2"
    cli.remember(str(tmp_path), "internal")                    # PC 기억이 바뀌어도 resume은 시작한 환경을 따른다
    assert cli.resume_where(_args(tmp_path)) == "external"
    io2 = FakeIO(["승인"])
    assert cli.main(root + ["resume"], judge=Judge(FakeClient()), io=io2) == 2
    assert not any("시작했습니다" in t for t in io2.out)
    assert cli.main(root + ["resume", "--profile", "internal"], judge=Judge(FakeClient()), io=FakeIO([])) == 1
