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
    assert pipe(tmp_path, FakeClient(), profile="external").start(pkg) == 5          # S2X 보강 대기(9.12)
    assert pipe(tmp_path, FakeClient(), profile="external").resume() == 5            # 새 패키지 없이 이어 가면 다시 멈춘다(건너뛰지 않음)
    assert "보강 수집이 아직 반영되지 않았습니다" in capsys.readouterr().out
    p = Pipeline(settings_mod.load(data_root=tmp_path, profile="external"), Judge(FakeClient()),
                 ConsoleIO([], interactive=False), skip_supplement="네트워크 차단", skip_media="네트워크 차단")
    assert p.resume() == 4                                                            # 사유를 밝혀야만 보강 없이 진행
    out = capsys.readouterr().out
    assert "보강 없이 진행(사유: 네트워크 차단)" in out and "— 자동 승인" in out and "1단계 판정 보류 1건은 묻지 않았습니다" in out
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
    assert pipe(tmp_path, FakeClient(), profile="external").start(pkg) == 5
    assert pipe(tmp_path, FakeClient()).resume() == 1
    assert "`--profile external`" in capsys.readouterr().out
    assert pipe(tmp_path, FakeClient(), ["승인"], profile="external").resume() == 5         # 같은 프로필이면 이어서 진행(보강 대기에서 다시 멈춤)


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
    assert cli.resolve_where(_args(tmp_path, "internal"), FakeIO([]))[0] == "internal"        # 1) --profile
    monkeypatch.setenv("MTCAX_PROFILE", "external")                                          # 환경변수는 쓰지 않는다
    io = FakeIO(["엉뚱", "1"])                                                                 # 3) 질문(해석 불가면 다시)
    assert cli.resolve_where(_args(tmp_path), io) == ("internal", "방금 답(이 PC에 기억함)")
    assert any("이 PC는 사내 PC입니까?" in t for t in io.out) and any(t.startswith("오류:") for t in io.out)
    assert cli.remembered(str(tmp_path)) == "internal"
    assert cli.resolve_where(_args(tmp_path), FakeIO([]))[0] == "internal"                    # 2) 기억한 답이면 묻지 않는다


def test_where_defaults_to_external(tmp_path, monkeypatch):
    assert cli.resolve_where(_args(tmp_path), FakeIO([""]))[0] == "external"                  # Enter = 사외
    assert cli.remembered(str(tmp_path)) == "external"
    cli.local_path(str(tmp_path)).unlink()
    out = cli.resolve_where(_args(tmp_path), ConsoleIO(interactive=False))                    # 답할 사람이 없으면 사외, 기억하지 않음
    assert out == ("external", "답이 없어 기본값(사외)") and cli.remembered(str(tmp_path)) is None


def test_where_command(tmp_path, capsys, monkeypatch):
    root = ["--data-root", str(tmp_path)]
    assert cli.main(root + ["where"]) == 0 and "아직 정하지 않았습니다" in capsys.readouterr().out
    assert cli.main(root + ["where", "--set", "internal"]) == 0 and cli.remembered(str(tmp_path)) == "internal"
    assert cli.main(root + ["where"]) == 0 and "사내 PC — 사내 프로세스" in capsys.readouterr().out
    assert cli.main(root + ["where", "--clear"]) == 0 and cli.remembered(str(tmp_path)) is None


def test_run_asks_then_resume_follows_started_environment(tmp_path, monkeypatch):
    pkg = make_package(tmp_path, sample_records())
    root = ["--data-root", str(tmp_path)]
    io = FakeIO(["2"])                                         # 사외 → S2X 보강 대기에서 멈춤
    assert cli.main(root + ["run", "--package", str(pkg)], judge=Judge(FakeClient()), io=io) == 5
    assert any("실행 환경: 사외 PC — 사외 전체 진행 (방금 답" in t for t in io.out)
    st = json.loads((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert st["profile"] == "external" and st["stage"] == "S2X"
    cli.remember(str(tmp_path), "internal")                    # PC 기억이 바뀌어도 resume은 시작한 환경을 따른다
    assert cli.resume_where(_args(tmp_path)) == "external"
    io2 = FakeIO(["승인"])
    assert cli.main(root + ["resume"], judge=Judge(FakeClient()), io=io2) == 5        # 보강 없이 넘어가지 않는다
    assert cli.main(root + ["resume", "--skip-supplement", "시험", "--skip-media", "시험"], judge=Judge(FakeClient()), io=FakeIO(["승인"])) == 2
    assert not any("시작했습니다" in t for t in io2.out)
    assert cli.main(root + ["resume", "--profile", "internal"], judge=Judge(FakeClient()), io=FakeIO([])) == 1


# 경쟁사 레이더 초안(설계서 9.8, 2026-12-03 확정): 모델이 칩메이커 기사의 영역·단계를 채우고 편집자는 특이사항만 고친다 -----

import yaml as _yaml

from internal import render
from test_internal import FakeIO


def chip_client(radar=None):
    """Lam Research 사건을 칩메이커(T1) 기사로 만든다. radar: s6_radar 응답 함수(없으면 기본 응답)."""
    c = FakeClient()
    base = c.r_s4_score

    def s4(user):
        out = base(user)
        if '"subject": "Lam Research"' in user:
            out["primary_topic"] = "T1_CHIPMAKER"
        return out
    c.overrides["s4_score"] = s4
    if radar:
        c.overrides["s6_radar"] = radar
    return c


def test_radar_draft_prefills_template_and_ships_without_edits(tmp_path):
    pkg = make_package(tmp_path, sample_records())
    st = settings_mod.load(data_root=tmp_path, profile="internal")
    st.config["internal"]["radar_rows"] = None                # 견본 회사는 고정 레이더 8곳에 없다
    client = chip_client()
    io = FakeIO(["1", "승인"])
    assert Pipeline(st, Judge(client), io).start(pkg) == 2                      # 발송 확인에서 답이 없어 멈춤
    radar = tmp_path / "review" / f"{WEEK}-radar.yaml"
    tpl = _yaml.safe_load(radar.read_text(encoding="utf-8"))
    chip = [k for k, v in tpl.items() if v["chipmaker"]]
    assert len(chip) == 1 and tpl[chip[0]]["area"] == "defect" and tpl[chip[0]]["stage"] == "deployed"
    assert tpl[chip[0]]["company"] == "표시 회사"
    assert all(v["area"] is None for k, v in tpl.items() if k not in chip)          # 칩메이커가 아닌 기사는 초안을 쓰지 않는다
    text = radar.read_text(encoding="utf-8")
    assert "# AI 초안: 결함 원인 분석을 생산 라인에서 운영 중 (근거 " in text
    assert "경쟁사 레이더 초안(AI)" in io.text and "표시 회사 · 결함·수율 분석 · 적용 — 결함 원인 분석" in io.text
    assert sum(1 for n, _ in client.calls if n == "s6_radar") == 1
    assert Pipeline(st, Judge(client), FakeIO(["1"])).resume(WEEK) == 0         # 편집자가 손대지 않으면 초안대로
    html = (tmp_path / "out_internal" / WEEK / render.html_file_name(WEEK)).read_text(encoding="utf-8")
    assert "경쟁사 레이더" in html and "표시 회사" in html and "background:#ffd60a;border:2px solid #e0201b" in html   # 누적 레이더: 적용 기둥에 이번 주 붉은 테
    hist = [__import__("json").loads(x) for x in (tmp_path / "ledger" / "radar.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(e["issue_week"], e["company"], e["area"], e["stage"]) for e in hist] == [(WEEK, "표시 회사", "defect", "deployed")]   # 누적 대장에 쌓인다
    assert "AI 초안" not in html and "결함 원인 분석을 생산 라인에서 운영 중" not in html     # 이유·근거 주석은 radar.yaml에만 있다


def test_radar_draft_made_in_s7_and_shown_in_review2(tmp_path):
    """레이더 초안은 원고 단계(S7 끝)에서 만들어져 검토 요청 ②에서 이미 보인다(2026-12-06). 발송 확인에서 다시 만들지 않는다."""
    pkg = make_package(tmp_path, sample_records())
    st = settings_mod.load(data_root=tmp_path, profile="internal")
    client = chip_client()
    io = FakeIO(["1"])                                                           # 검토 ①까지만 답하고 검토 ②에서 멈춘다
    assert Pipeline(st, Judge(client), io).start(pkg) == 2
    state = _yaml.safe_load((tmp_path / "review" / f"{WEEK}-state.json").read_text(encoding="utf-8"))
    assert state["stage"] == "R2"
    radar = tmp_path / "review" / f"{WEEK}-radar.yaml"
    assert radar.exists()
    assert "검토 요청 ②" in io.text and "경쟁사 레이더 초안(AI)" in io.text and "표시 회사 · 결함·수율 분석 · 적용" in io.text
    assert Pipeline(st, Judge(client), FakeIO(["승인", "1"])).resume(WEEK) == 0
    assert sum(1 for n, _ in client.calls if n == "s6_radar") == 1


def test_radar_editor_feedback_overrides_draft(tmp_path):
    pkg = make_package(tmp_path, sample_records())
    st = settings_mod.load(data_root=tmp_path, profile="internal")
    st.config["internal"]["radar_rows"] = None                # 견본 회사는 고정 레이더 8곳에 없다
    client = chip_client()
    assert Pipeline(st, Judge(client), FakeIO(["1", "승인"])).start(pkg) == 2
    radar = tmp_path / "review" / f"{WEEK}-radar.yaml"
    tpl = _yaml.safe_load(radar.read_text(encoding="utf-8"))
    chip = next(k for k, v in tpl.items() if v["chipmaker"])
    tpl[chip].update(stage="pilot", company="고친 이름")                         # 특이사항: 단계·표기를 편집자가 고침
    radar.write_text(_yaml.safe_dump(tpl, allow_unicode=True), encoding="utf-8")
    assert Pipeline(st, Judge(client), FakeIO(["1"])).resume(WEEK) == 0
    html = (tmp_path / "out_internal" / WEEK / render.html_file_name(WEEK)).read_text(encoding="utf-8")
    assert "고친 이름" in html and "background:#cfcfcf;border:2px solid #e0201b" in html and "표시 회사" not in html
    assert sum(1 for n, _ in client.calls if n == "s6_radar") == 1               # 이미 있는 파일은 다시 만들지 않는다


def test_radar_draft_failure_leaves_blank_and_warns(tmp_path):
    pkg = make_package(tmp_path, sample_records())
    st = settings_mod.load(data_root=tmp_path, profile="internal")

    def bad(user):
        eid = __import__("re").search(r"event_id: (\S+)", user).group(1)
        return {"event_id": eid, "area": "unknown_code", "stage": "deployed", "company": "x", "reason": "r", "evidence_ids": []}
    io = FakeIO(["1", "승인"])
    assert Pipeline(st, Judge(chip_client(bad)), io).start(pkg) == 2
    tpl = _yaml.safe_load((tmp_path / "review" / f"{WEEK}-radar.yaml").read_text(encoding="utf-8"))
    chip = next(k for k, v in tpl.items() if v["chipmaker"])
    assert tpl[chip]["area"] is None and tpl[chip]["stage"] is None
    assert "⚠ 레이더 칸이 비어 있는 칩메이커 기사: 01" in io.text
    assert "# AI 초안 실패" in (tmp_path / "review" / f"{WEEK}-radar.yaml").read_text(encoding="utf-8")


def test_radar_draft_validator_accepts_codes_and_short_korean_area():
    from internal import radar as rd
    recs = {r["doc_id"]: r for r in sample_records()}
    d = next(iter(recs))
    art, ev = {"event_id": "E1"}, {"doc_ids": [d]}
    v = rd._validator(art, ev, recs)
    ok = {"event_id": "E1", "area": "logistics", "stage": "plan", "company": "", "reason": "r", "evidence_ids": [f"{d}/P1"]}
    assert v(ok) == [] and v(dict(ok, area="환경·안전")) == []
    assert v(dict(ok, area="unknown_code")) and v(dict(ok, area="아주 긴 새 영역 이름 열두 글자 넘음")) and v(dict(ok, evidence_ids=[]))


def test_core_media_stage_waits_writes_targets_and_skips(tmp_path, capsys):
    """S6M(9.8, 2026-12-07): 핵심 기사 자료 중 이미지가 없는 자료를 manual/media-docs.json에 적고 멈춘다(종료 코드 5). 사유를 밝히면 건너뛴다."""
    pkg = make_package(tmp_path, sample_records())
    skip_sup = dict(skip_supplement="네트워크 차단")
    p = Pipeline(settings_mod.load(data_root=tmp_path, profile="external"), Judge(FakeClient()), ConsoleIO([], interactive=False), **skip_sup)
    assert p.start(pkg) == 5          # 먼저 S2X 대기
    p = Pipeline(settings_mod.load(data_root=tmp_path, profile="external"), Judge(FakeClient()), ConsoleIO([], interactive=False), **skip_sup)
    assert p.resume() == 5            # S6M 대기
    f = tmp_path / "work" / WEEK / "manual" / "media-docs.json"
    assert f.is_file() and json.loads(f.read_text(encoding="utf-8"))["doc_ids"]
    assert "대표 이미지 후보를 받습니다" in capsys.readouterr().out
    p = Pipeline(settings_mod.load(data_root=tmp_path, profile="external"), Judge(FakeClient()), ConsoleIO([], interactive=False), **skip_sup)
    assert p.resume() == 5            # 새 패키지 없이는 다시 멈춘다
    p = Pipeline(settings_mod.load(data_root=tmp_path, profile="external"), Judge(FakeClient()), ConsoleIO([], interactive=False),
                 skip_media="네트워크 차단", **skip_sup)
    assert p.resume() == 4
    assert "이미지 수집 없이 진행(사유: 네트워크 차단)" in capsys.readouterr().out


def _published(tmp_path):
    d = _yaml.safe_load((tmp_path / "review" / f"{WEEK}-draft.yaml").read_text(encoding="utf-8"))
    return [a["event_id"] for a in d["articles"] if a["slot"] in ("core", "brief")]


def _make_stale(radar):
    tpl = _yaml.safe_load(radar.read_text(encoding="utf-8"))
    radar.write_text(_yaml.safe_dump({k.replace("EVT-", "EVT-OLD-"): v for k, v in tpl.items()}, allow_unicode=True), encoding="utf-8")


def test_restart_discards_old_radar_file(tmp_path):
    """처음부터 다시 하면 이전 레이더 입력 파일을 .bak으로 옮기고 초안을 새로 만든다(2026-12-13, W51 시험: 사건 번호가 밀려 레이더가 빈 채로 나옴)."""
    pkg = make_package(tmp_path, sample_records())
    st = settings_mod.load(data_root=tmp_path, profile="internal")
    client = chip_client()
    assert Pipeline(st, Judge(client), FakeIO(["1"])).start(pkg) == 2                 # 검토 ②에서 멈춤
    radar = tmp_path / "review" / f"{WEEK}-radar.yaml"
    _make_stale(radar)
    io = FakeIO(["1"])
    assert Pipeline(st, Judge(client), io).start(pkg, restart=True) == 2
    assert (tmp_path / "review" / f"{WEEK}-radar.yaml.bak").exists() and "radar.yaml.bak" in io.text
    tpl = _yaml.safe_load(radar.read_text(encoding="utf-8"))
    assert list(tpl) == _published(tmp_path) and "표시 회사 · 결함·수율 분석 · 적용" in io.text


def test_stale_radar_file_is_rebuilt_at_send_confirmation(tmp_path):
    """레이더 입력 파일이 이번 원고의 게재 기사를 담고 있지 않으면 발송 확인에서 새로 만든다. 맞는 파일은 그대로 둔다."""
    pkg = make_package(tmp_path, sample_records())
    st = settings_mod.load(data_root=tmp_path, profile="internal")
    st.config["internal"]["radar_rows"] = None                # 견본 회사는 고정 레이더 8곳에 없다
    client = chip_client()
    assert Pipeline(st, Judge(client), FakeIO(["1"])).start(pkg) == 2
    radar = tmp_path / "review" / f"{WEEK}-radar.yaml"
    _make_stale(radar)
    io = FakeIO(["승인", "1"])
    assert Pipeline(st, Judge(client), io).resume(WEEK) == 0
    assert list(_yaml.safe_load(radar.read_text(encoding="utf-8"))) == _published(tmp_path)
    html = (tmp_path / "out_internal" / WEEK / render.html_file_name(WEEK)).read_text(encoding="utf-8")
    assert "표시 회사" in html                                                        # 새 초안이 발송본 레이더에 실린다
