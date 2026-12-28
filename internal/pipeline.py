"""사내 파이프라인 상태 기계(설계서 9.1). 단계마다 review/{issue_week}-state.json에 저장하므로 중단 후 이어서 실행할 수 있다.

단계: S1 → S2 → S3 → S4 → S5 → S5R(재채점 확인) → R1(검토 요청 ①, 필요할 때만) → S6 → S7 → R2(검토 요청 ②) → R3(발송 확인) → S8 → DONE
검토 지점에서는 사용자가 요청하지 않아도 9.2 형식의 검토 요청을 먼저 출력하고 응답을 기다린다.
"""
import copy
import json
import sys
from datetime import datetime

import yaml

from . import checks, draft as draftmod, fingerprint, glossary as glossmod, events as ev_mod, fit as fit_mod, metrics, render, review as rv, score as sc_mod
from . import core_images, select as sel, trace as trace_mod
from .common import add_flag
from .draft import SUMMARY_SCHEMA, load_draft, publisher_name, save_draft
from .intake import IntakeError, load_package
from .llm import AutoJudgeFailed, Pending, ResponseCache, is_truncated
from .review import ReviewError
from .reviewlog import ReviewLog, append_jsonl, now_iso
from .s7 import run_s7
from .settings import TOPICS

STAGES = ["S1", "S2", "S2X", "S3", "S4", "S5", "S5R", "R1", "S6M", "S6", "S7", "R2", "R3", "S8", "DONE"]
STEP_NAME = {"S1": "S1 반입 검증", "S2": "S2 1단계 적합도", "S2X": "S2X 보강 수집", "S3": "S3 사건 묶음·대장 대조", "S4": "S4 2단계 중요도",
             "S5": "S5 자동 편성", "S5R": "S5R 재채점 확인", "S6M": "S6M 핵심 기사 이미지 수집", "S6": "S6 원고·머리부 초안", "S7": "S7 원고 자동 검사", "S8": "S8 발송·대장 갱신"}
TOPIC_NAME = {"T1_CHIPMAKER": "칩메이커", "T2_EQUIPMENT": "반도체 설비사", "T3_SOLUTION": "설비사 외 제조 솔루션 공급사",
              "T4_PHYSICAL_AI": "Physical AI"}


class SupplementWait(Exception):
    """사외 프로필 보강 수집 대기(9.12): 수집기로 보강 자료를 모아 새 패키지를 만든 뒤 resume한다."""


class Interrupted(Exception):
    """사용자가 중단했거나 입력이 끊김. 상태는 저장돼 있다."""


class Restart(Exception):
    """사용자가 '처음부터'를 입력함."""


class NeedAnswer(Exception):
    """검토 요청에 답할 사람이 없는 환경(표준입력이 터미널이 아니고 --answer도 없음)."""


class ConsoleIO:
    """answers: --answer로 받은 응답(앞에서부터 한 번씩 쓴다). interactive가 거짓이면 입력을 기다리지 않고 NeedAnswer를 낸다."""

    def __init__(self, answers=None, interactive=None):
        self.answers = list(answers or [])
        self.interactive = sys.stdin.isatty() if interactive is None else interactive

    def write(self, text=""):
        print(text, flush=True)

    def read(self):
        if self.answers:
            return self.answers.pop(0)
        if not self.interactive:
            raise NeedAnswer()
        try:
            return input()
        except EOFError:
            raise Interrupted()


class Pipeline:
    def __init__(self, settings, judge, io=None, clock=None, fresh=False, skip_supplement=None, skip_media=None):
        self.fresh = fresh
        self.skip_media = (skip_media or "").strip() or None    # 이미지를 받을 수 없을 때만(사유 필수, 2026-12-07)
        self.skip_supplement = (skip_supplement or "").strip() or None    # 보강을 할 수 없을 때만(사유 필수, 2026-12-04)
        self.s = settings
        self.cfg = {**settings.internal, "media_source_types": settings.config["collection"]["media_source_types"]}
        self.judge = judge
        if judge is not None and settings.llm_cfg.get("max_input_chars"):
            judge.max_input_chars = settings.llm_cfg["max_input_chars"]
        self.io = io or ConsoleIO()
        self.clock = clock or now_iso
        self.state = None
        self.week = None
        self.pkg = None
        self.log = None

    # 진입점 -------------------------------------------------------------------

    def start(self, package_dir, issue_week=None, restart=False):
        """새로 시작한다. 반환: 종료 코드(0 정상, 1 반입 실패·기존 상태 충돌)."""
        try:
            pkg = load_package(package_dir, self.s.lead_min_chars, self.s.intake_min, issue_week)
        except IntakeError as e:
            self.io.write(f"S1 반입 검증 …")
            self.io.write(str(e))
            return 1
        week = pkg.issue_week
        path = self.s.state_path(week)
        if path.exists() and not restart:
            old = json.loads(path.read_text(encoding="utf-8"))
            self.io.write(f"{week}의 진행 상태가 이미 있습니다(단계 {old['stage']}). "
                          "이어서 하려면 `python -m internal resume`, 처음부터 다시 하려면 `--restart`를 붙이세요.")
            return 1
        self.week, self.pkg = week, pkg
        self.log = ReviewLog(self.s.review_log_path(week), self.clock)
        self.attach_cache()
        if restart and path.exists():
            self.log.write(kind="restart", review="-")
            self.discard_radar("처음부터 다시 시작")
        self.state = {"version": 1, "issue_week": week, "profile": self.s.profile, "package_dir": str(pkg.directory), "stage": "S1",
                      "created_at": self.clock(), "updated_at": self.clock(), "issue_type": None, "fit": {}, "events": [],
                      "counts": {"pass_docs": 0, "events": 0, "candidates": 0, "core_eligible": 0}, "warnings": [],
                      "failed_gen": [], "metrics": {}, "review_log": [], "intake_warnings": pkg.warnings,
                      "fingerprint": {}, "fp_changes": []}
        return self._run()

    def resume(self, issue_week=None):
        week = issue_week or self.latest_unfinished()
        if not week:
            self.io.write("이어서 할 진행 상태가 없습니다. `python -m internal run --package DIR`로 시작하세요.")
            return 1
        path = self.s.state_path(week)
        if not path.exists():
            self.io.write(f"{week}의 진행 상태가 없습니다.")
            return 1
        self.state = json.loads(path.read_text(encoding="utf-8"))
        self.week = week
        if (self.state.get("profile") or None) != self.s.profile:
            started = self.state.get("profile")
            started = started or "internal"
            self.io.write(f"{week}은(는) " + ("사외 전체 진행" if started == "external" else "사내 프로세스")
                          + f"으로 시작했습니다. resume은 `--profile`을 빼거나 `--profile {started}`로 이어 가세요.")
            return 1
        if self.state["stage"] == "DONE":
            self.io.write(f"{week}은(는) 이미 발송본 생성까지 끝났습니다.")
            return 0
        try:
            self.pkg = load_package(self.state["package_dir"], self.s.lead_min_chars, self.s.intake_min, week)
        except IntakeError as e:
            self.io.write(str(e))
            return 1
        self.log = ReviewLog(self.s.review_log_path(week), self.clock)
        self.attach_cache()
        self.refresh_fingerprint()
        return self._run()

    def attach_cache(self):
        """모델 응답 저장(9.11). --fresh이면 저장된 응답을 읽지 않는다. --restart는 저장을 지우지 않는다."""
        if self.judge is not None and hasattr(self.judge.client, "set_dir"):
            self.judge.client.set_dir(self.s.review_path(self.week, "llm"))
        if self.judge is not None:
            self.judge.cache = ResponseCache(self.s.review_path(self.week, "llm-cache.jsonl"), read=not self.fresh)

    def refresh_fingerprint(self):
        """실행 지문을 갱신하고 직전 호와 비교한다. 모델 이름은 첫 호출 뒤에야 알 수 있어 S5에서 다시 비교한다."""
        old = self.state.get("fingerprint") or {}
        fp = fingerprint.current(self.s, old.get("model"))
        self.state["fingerprint"] = fp
        self.state["fp_changes"] = fingerprint.changed(fingerprint.previous(self.s.pilot_csv, self.week), fp)

    def latest_unfinished(self):
        best = None
        for p in sorted(self.s.review_dir.glob("*-state.json")) if self.s.review_dir.exists() else []:
            st = json.loads(p.read_text(encoding="utf-8"))
            if st["stage"] != "DONE" and (best is None or st["updated_at"] > best[0]):
                best = (st["updated_at"], st["issue_week"])
        return best[1] if best else None

    def statuses(self):
        out = []
        for p in sorted(self.s.review_dir.glob("*-state.json")) if self.s.review_dir.exists() else []:
            st = json.loads(p.read_text(encoding="utf-8"))
            out.append((st["issue_week"], st["stage"], st.get("issue_type"), st["updated_at"]))
        return out

    # 상태 기계 ------------------------------------------------------------------

    @property
    def records(self):
        """반입 자료. 이미지 묶음이 없으면 이미지 후보를 쓰지 않도록 media를 비운 사본을 돌려준다."""
        recs = self.pkg.records
        if self.pkg.media_zip is None and any(r.get("media") for r in recs.values()):
            return {d: dict(r, media=[]) for d, r in recs.items()}
        return recs

    def save(self):
        self.state["updated_at"] = self.clock()
        p = self.s.state_path(self.week)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def goto(self, stage):
        self.state["stage"] = stage
        self.save()

    def _run(self):
        while True:
            try:
                while self.state["stage"] != "DONE":
                    getattr(self, "step_" + self.state["stage"])()
                return 0
            except Pending as p:
                self.save()
                for path in p.paths:
                    self.io.write(f"모델 응답 대기: {path}")
                self.io.write("각 요청 파일 옆에 같은 번호의 .response.json(모델이 돌려줄 JSON 객체)을 쓴 뒤 "
                              "`python -m internal resume --llm-backend file`로 이어서 진행하세요.")
                return 3
            except SupplementWait:
                self.save()
                return 5
            except NeedAnswer:
                self.save()
                self.io.write("검토 요청에 답이 필요합니다. 위 요청을 확인하고 "
                              "`python -m internal resume --answer \"응답\"`으로 이어서 진행하세요.")
                return 4
            except Interrupted:
                self.save()
                self.io.write("중단했습니다. `python -m internal resume`으로 이어서 진행할 수 있습니다.")
                return 2
            except Restart:
                self.log.write(kind="restart", review="-")
                self.discard_radar("처음부터 다시 시작")
                self.state.update(stage="S1", fit={}, events=[], warnings=[], metrics={}, review_log=[], failed_gen=[],
                                  issue_type=None, pending_review=None, supplement=None, rescore=None, media=None)
                self.save()

    def step_header(self, stage, note=""):
        self.io.write(f"{STEP_NAME[stage]} …{(' ' + note) if note else ''}")

    # S1~S5 -----------------------------------------------------------------------

    def step_S1(self):
        self.step_header("S1", self.pkg.media_note if self.pkg.media_zip is None and "없어" in self.pkg.media_note else "")
        self.refresh_fingerprint()
        if self.state["fp_changes"]:
            self.io.write(fingerprint.notice(self.state["fp_changes"]))
        self.goto("S2")

    def step_S2(self):
        if not self.records:
            self.step_header("S2", "생략(반입 자료 0건)")
            self.state["issue_type"] = "현황호"
            self.goto("S3")
            return
        self.step_header("S2")
        self.state["fit"] = fit_mod.run_fit(self.judge, self.records, bool(self.cfg.get("auto_fix_format")))
        self.promote_partial()
        self.goto("S2X")

    # 보강 수집 루프(9.12, 사외 프로필) ------------------------------------------------------

    def supplement_targets(self):
        """본문만으로 분야를 정하지 못한 자료(1단계 '분야 판정 불가'). 경쟁사가 보이는 자료 먼저, 그다음 최신 발행.
        supplement_max가 0(또는 비어 있음)이면 전부(2026-12-04 기본값), 양수면 그 건수까지."""
        from collector.competitors import find_company
        comps = self.cfg.get("competitors") or []
        recs = self.records
        held = [d for d, f in self.state["fit"].items() if f["decision"] == "HOLD" and f.get("note") == "분야 판정 불가"]

        def key(d):
            r = recs[d]
            return (0 if find_company(comps, r.get("title"), r.get("publisher")) else 1,
                    "".join(chr(255 - ord(c)) for c in (r.get("published_date") or "")), d)
        cap = self.cfg.get("supplement_max") or 0
        out = sorted(held, key=key)
        return out[:cap] if cap > 0 else out

    def promote_partial(self):
        """'부분 관련' 보류 중 경쟁사·당사·지정 행사 자료는 채점(S3·S4)으로 보낸다(2026-12-07, 설계서 9.3).
        W50에서 트리니티 팹·세미콘 코리아·인텔 패키징 같은 경쟁사·업계 소식이 1만 받아 채점 없이 더 볼 거리 후보로만 남았다.
        지면은 채점 점수와 게재 하한이 정하므로, 점수가 낮으면 그대로 더 볼 거리로 간다. 설정 partial_to_score(기본 true)."""
        if not self.cfg.get("partial_to_score", True):
            return 0
        from collector.competitors import find_company
        comps = list(self.cfg.get("competitors") or []) + ([self.cfg["own_company"]] if self.cfg.get("own_company") else [])
        terms = [t.lower() for t in self.cfg.get("partial_to_score_terms") or []]
        n = 0
        for d, f in self.state["fit"].items():
            if f["decision"] != "HOLD" or f.get("note") != fit_mod.HOLD_PARTIAL or d not in self.records:
                continue
            r = self.records[d]
            text = f"{r.get('title') or ''} {r.get('publisher') or ''}"
            if find_company(comps, r.get("title"), r.get("publisher")) or any(t in text.lower() for t in terms):
                f.update(decision="ADVANCE", note="부분 관련 채점")
                add_flag(f, "부분 관련 채점")
                n += 1
        if n:
            self.io.write(f"부분 관련 자료 중 경쟁사·당사·지정 행사 {n}건을 채점으로 보냅니다(지면은 점수로 정함)")
        return n

    def supplement_path(self):
        return self.s.data_root / "work" / self.week / "manual" / "supplement.json"

    def step_S2X(self):
        """1회 보강: 대상 목록을 남기고 멈춘다(종료 코드 5). 새 패키지 revision으로 resume하면 S2를 다시 돌려(이전 자료는 저장된 응답)
        보강 자료가 분야를 정한 대상은 그 자료와 함께 다음 단계로 보낸다. 새 revision 없이 resume하면 건너뛴다."""
        sup = self.state.get("supplement")
        if not self.cfg.get("supplement_loop") or not self.records:
            self.goto("S3")
            return
        if sup is None:
            targets = self.supplement_targets()
            if not targets:
                self.state["supplement"] = {"status": "none", "targets": []}
                self.goto("S3")
                return
            recs = self.records
            items = [{"doc_id": d, "url": recs[d]["source_url"], "title": recs[d].get("title"), "publisher": recs[d].get("publisher"),
                      "published_date": recs[d].get("published_date"), "links": recs[d].get("links") or []} for d in targets]
            p = self.supplement_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"issue_week": self.week, "targets": items}, ensure_ascii=False, indent=1), encoding="utf-8")
            self.state["supplement"] = {"status": "waiting", "targets": targets, "revision": self.pkg.doc["revision"],
                                        "doc_ids": sorted(recs)}
            self.save()
            links = sum(1 for i in items if i["links"])
            self.step_header("S2X", f"분야를 정하지 못한 자료 {len(targets)}건(본문 링크가 있는 자료 {links}건) → {p}")
            self.supplement_howto()
            raise SupplementWait()
        if sup["status"] == "waiting":
            rev = self.pkg.doc["revision"]
            if rev <= sup["revision"] and not self.skip_supplement:
                # 보강은 건너뛰지 않는다(2026-12-04): 새 패키지 없이 resume하면 같은 안내를 다시 내고 멈춘다.
                # 수집을 할 수 없을 때만 `resume --skip-supplement "사유"`로 넘긴다(사유는 진행 기록에 남는다).
                self.step_header("S2X", f"보강 수집이 아직 반영되지 않았습니다(패키지 r{rev} 그대로)")
                self.supplement_howto()
                raise SupplementWait()
            if rev <= sup["revision"]:
                sup.update(status="skipped", reason=self.skip_supplement)
                self.step_header("S2X", f"보강 없이 진행(사유: {self.skip_supplement})")
            else:
                unhandled = self.unhandled_supplement(sup["targets"])
                if unhandled and not self.skip_supplement:
                    # 보강 완료 판정(4.5.1): 새 revision만으로 끝난 것으로 보지 않는다. 대상마다 본문 링크 수집·보강 후보·검색 근거 중
                    # 하나가 있어야 한다. 없으면 같은 대상으로 다시 멈춘다(수집할 수 없으면 --skip-supplement "사유")
                    self.step_header("S2X", f"새 패키지 r{rev}에 처리 근거가 없는 보강 대상 {len(unhandled)}건: " + ", ".join(unhandled))
                    self.supplement_howto()
                    raise SupplementWait()
                if unhandled:
                    sup["unhandled_reason"] = self.skip_supplement
                self.step_header("S2X", f"새 패키지 r{rev} 반영")
                self.state["fit"] = fit_mod.run_fit(self.judge, self.records, bool(self.cfg.get("auto_fix_format")))
                self.promote_partial()
                added = sorted(set(self.records) - set(sup["doc_ids"]))
                promoted = self.promote_supplemented(sup["targets"], added)
                sup.update(status="done", added=added, promoted=promoted, unhandled=unhandled)
                self.io.write(f"보강 자료 {len(added)}건 추가, 분야가 정해진 대상 {len(promoted)}건")
            self.state["metrics"]["supplement"] = {"targets": len(sup["targets"]), "added": len(sup.get("added") or []),
                                                   "promoted": len(sup.get("promoted") or [])}
            self.state["metrics"]["supplement"]["unhandled"] = len(sup.get("unhandled") or [])
            self.log.write(kind="supplement", review="S2X", **self.state["metrics"]["supplement"],
                           **({"skip_reason": sup["reason"]} if sup.get("reason") else {}))
        self.goto("S3")

    def unhandled_supplement(self, targets):
        """처리 근거가 없는 보강 대상. 근거: 대상 doc_id를 가리키는 수집 기록(본문 링크·보강 후보) 또는 manifest의 searched 기록."""
        cov = ((self.pkg.manifest or {}).get("discovery") or {}).get("supplement") or {}
        # 수집기가 대상의 본문 링크·보강 후보를 실제로 수집한 기록(merged 기준, 부분 수집 포함)도 근거로 본다.
        # intake에는 complete 레코드만 들어오므로 레코드만 보면 수집했지만 본문이 부족했던 대상을 미처리로 잘못 센다.
        searched = {t for t, row in (cov.get("targets") or {}).items()
                    if row.get("searched_by") or row.get("body_link_docs") or row.get("llm_docs")}
        hit = set()
        for r in self.records.values():
            for x in r.get("discovery") or []:
                q = x.get("query") or ""
                hit.update(t for t in targets if q.startswith(f"[보강] {t}"))
        return [t for t in targets if t not in hit and t not in searched]

    def supplement_howto(self):
        weeks = " --weeks 2" if self.pkg.doc.get("window_weeks") == 2 else ""
        self.io.write("\n".join([
            "보강 수집을 한 번 합니다(건너뛰지 않음). 차례로 실행하세요(본문 속 링크는 수집기가 자동으로 따라갑니다):",
            f"  1) python -m collector prompt --issue-week {self.week}{weeks} --supplement   → prompts/supplement.txt로 후보 URL 탐색,"
            f" 답을 candidates/{{claude|gpt|gemini}}-supplement.json에 저장",
            f"  2) python -m collector run --issue-week {self.week}{weeks}",
            f"  3) python -m collector package --issue-week {self.week}{weeks}",
            "  4) python -m internal resume",
            "수집을 할 수 없을 때만(네트워크 차단 등) `python -m internal resume --skip-supplement \"사유\"`로 보강 없이 진행합니다."]))

    def promote_supplemented(self, targets, added):
        """보강 자료(발견 경로 query에 대상 doc_id가 남는다)가 1단계를 통과하면 대상 자료도 통과시켜 같은 사건으로 묶일 수 있게 한다."""
        fit, recs, out = self.state["fit"], self.records, []
        for t in targets:
            if fit.get(t, {}).get("decision") != "HOLD":
                continue
            found = [d for d in added if fit.get(d, {}).get("decision") == "ADVANCE"
                     and any(t in (x.get("query") or "") for x in recs[d]["discovery"])]
            if found:
                fit[t].update(decision="ADVANCE", note=f"보강 자료로 진행({len(found)}건)")
                fit[t].setdefault("flags", []).append("보강으로 진행")
                out.append(t)
        return out

    def step_S3(self):
        if not self.records:
            self.step_header("S3", "생략")
            self.goto("S4")
            return
        self.step_header("S3")
        events = ev_mod.build_events(self.judge, self.records, self.state["fit"], self.week, self.cfg["article_title_max"])
        ledger = ev_mod.load_ledger(self.s.ledger_path)
        ev_mod.match_ledger(self.judge, events, self.records, ledger, self.week, self.cfg["ledger_lookback_issues"],
                             self.cfg.get("ledger_compare_issues", 0))
        self.state["events"] = events
        self.goto("S4")

    def step_S4(self):
        if not self.records:
            self.step_header("S4", "생략")
            self.goto("S5")
            return
        self.step_header("S4")
        sc_mod.score_events(self.judge, self.state["events"], self.records, self.state["fit"], self.cfg)
        for e in self.state["events"]:
            if e["status"] == "PENDING":      # 방어: 채점되지 않은 사건은 보류로 둔다
                e.update(status="HOLD", note="채점 누락")
        self.goto("S5")

    def refresh_fingerprint_model(self):
        model = self.judge.served_model if self.judge is not None else None
        if model:
            self.state["fingerprint"]["model"] = model
            prev = fingerprint.previous(self.s.pilot_csv, self.week)
            self.state["fp_changes"] = fingerprint.changed(prev, self.state["fingerprint"])

    def counts(self):
        evs = self.state["events"]
        return {"pass_docs": sum(1 for f in self.state["fit"].values() if f["decision"] == "ADVANCE"),
                "events": sum(1 for e in evs if e["kind"] == "event"),
                "candidates": sum(1 for e in evs if e["slot"] in ("core", "brief")),
                "core_eligible": len(sel.core_eligible(evs, self.cfg))}

    def step_S5(self):
        self.step_header("S5")
        evs = self.state["events"]
        self.refresh_fingerprint_model()
        limit = self.s.llm_cfg.get("max_input_chars")
        for e in evs:     # 입력이 잘린 문서가 있는 사건은 표시한다(9.11)
            if any(is_truncated(self.records[d], limit) for d in e["doc_ids"]):
                add_flag(e, "본문 일부만 판정")
        if evs:
            sel.select(evs, self.cfg, self.records)
        for e in evs:
            e["auto_slot"], e["auto_rank"] = e["slot"], e["rank"]
        self.state["counts"] = self.counts()
        self.state["rescore"] = None
        sel.write_csv(self.s.selection_path(self.week), evs, self.records, self.cfg)
        self.goto("S5R")

    # 재채점 확인(9.5, 2026-12-01) -------------------------------------------------------

    def resolve_external_scores(self, items, alts):
        events = self.state["events"]
        by_id = {e["event_id"]: e for e in events}
        decisions = {}
        for item in items:
            eid = item["event_id"]
            event = by_id[eid]
            delta = abs(item["total"] - item["alt_total"]) if item["alt_total"] is not None else None
            if (delta is not None and delta < self.cfg.get("rescore_delta", 15)
                    and item["slot"] == item["alt_slot"]
                    and not (event.get("competitor") and event["slot"] == "out")):
                continue
            chosen, third = sc_mod.arbitrate(self.judge, event, alts[eid], self.records,
                                             self.state["fit"], self.cfg)
            item["third_total"] = third
            decisions[eid] = chosen
        for eid, chosen in decisions.items():
            event = by_id[eid]
            if chosen is None:
                event.update(status="HOLD", note="재채점 근거 부족 · 재검토 필요")
                add_flag(event, "재채점 재검토")
            else:
                event.update(chosen)
        sel.select(events, self.cfg, self.records)
        answers = {}
        for item in items:
            eid = item["event_id"]
            event = by_id[eid]
            reason = "재검토 필요" if decisions.get(eid, True) is None else (
                "독립 3차 평가 중앙값" if eid in decisions else "기존 평가 유지")
            event["rescore_history"] = (f"{item['total']} / {item['alt_total']} / {item.get('third_total')} · "
                                        f"{item['slot']} → {event['slot']} · {reason}")
            answers[eid] = {"slot": event["slot"], "reason": reason, "auto": True}
            self.edit_log({"review": "S5R", "action": "rescore_decision", "auto": True,
                           **item, "chosen": event["slot"], "reason": reason})
        self.state["metrics"]["rescore"] = {"checked": len(items), "crossed": len(decisions)}
        self.state["rescore"] = {"items": items, "answers": answers}
        self.state["counts"] = self.counts()
        sel.write_csv(self.s.selection_path(self.week), events, self.records, self.cfg)
        self.update_trace()
        self.goto("R1")

    def step_S5R(self):
        """편성된 사건을 한 번 더 채점한다(확인 채점). 그 결과로 핵심↔단신 경계를 넘는 사건만 편집자에게 핵심·단신을 묻는다.
        경계를 넘지 않으면 1차 점수와 편성을 그대로 쓴다. 확인 채점 결과와 답은 state['rescore']에 남아 이어서 할 수 있다."""
        evs = self.state["events"]
        rs = self.state.get("rescore")
        if rs is None:
            published = [e for e in evs if e["slot"] in ("core", "brief")] + sc_mod.near_boundary_out(evs, self.cfg)
            if not self.cfg.get("rescore_check", True) or self.judge is None or not published:
                self.step_header("S5R", "생략" + ("(설정 rescore_check: false)" if not self.cfg.get("rescore_check", True) else ""))
                self.state["rescore"] = {"items": [], "answers": {}, "skipped": True}
                self.update_trace()
                self.goto("R1")
                return
            self.step_header("S5R")
            alts = sc_mod.rescore_events(self.judge, evs, self.records, self.state["fit"], self.cfg)
            items = sel.rescore_crossings(evs, alts, self.cfg, self.records)
            if self.s.profile == "external" and self.cfg.get("independent_rescore") and not self.cfg.get("rescore_ask", True):
                self.resolve_external_scores(items, alts)
                return
            self.state["rescore"] = rs = {"items": items, "answers": {}}
            crossed = [i for i in items if i["crossed"]]
            self.state["metrics"]["rescore"] = {"checked": sum(1 for i in items if i["alt_status"] != "FAILED"),
                                                "crossed": len(crossed)}
            self.log.write(kind="rescore", review="S5R", checked=len(items), crossed=[i["event_id"] for i in crossed])
            for i in crossed:
                add_flag(next(e for e in evs if e["event_id"] == i["event_id"]), "재채점 차이")
            self.io.write(f"확인 채점 {len(items)}건(경계 아래 미게재 {sum(1 for i in items if i['slot'] == 'out')}건 포함)"
                          f" · 경계를 넘은 사건 {len(crossed)}건")
            self.save()
        by_id = {e["event_id"]: e for e in evs}
        rows, _, _ = rv.display_lists(evs)
        num = {e["event_id"]: f"{i}번" for i, e in enumerate(rows, 1)}
        for item in [i for i in rs["items"] if i["crossed"] and i["event_id"] not in rs["answers"]]:
            ev = by_id[item["event_id"]]
            label = num.get(ev["event_id"], ev["event_id"])
            if not self.cfg.get("rescore_ask", True):
                # 사외 프로필(9.12): 묻지 않고 1차 편성을 유지한다. 흔들림은 표시·수정 이력으로 남긴다
                rs["answers"][item["event_id"]] = {"slot": item["slot"], "reason": "자동: 1차 편성 유지(rescore_ask false)", "auto": True}
                self.io.write(f"재채점 확인 {label}: 다시 채점하면 {rv.SLOT_KO[item['alt_slot']]}이지만 묻지 않고 "
                              f"1차 편성({rv.SLOT_KO[item['slot']]})을 유지합니다"
                              + (" — 검토 ②의 '누락 점검'에 남깁니다" if item["slot"] == "out" else ""))
                self.edit_log({"review": "S5R", "action": "rescore_decision", "reason": rs["answers"][item["event_id"]]["reason"],
                               "auto": True, "auto_slot": item["slot"], "alt_slot": item["alt_slot"], "chosen": item["slot"],
                               "total": item["total"], "alt_total": item["alt_total"], "tiers": item["tiers"],
                               "alt_tiers": item["alt_tiers"], **self.event_brief(ev)})
                continue

            def handle(text, item=item):
                n = 3 if item["slot"] == "out" else 2
                return {1: "core", 2: "brief", 3: "out"}[rv.parse_choice(text, n)], rv.split_reason(text)[1]
            slot, reason = self.loop_review("R1-rescore", lambda: rv.render_rescore(item, ev, label), handle)
            rs["answers"][item["event_id"]] = {"slot": slot, "reason": reason}
            self.edit_log({"review": "S5R", "action": "rescore_decision", "reason": reason, "auto_slot": item["slot"],
                           "alt_slot": item["alt_slot"], "chosen": slot, "total": item["total"], "alt_total": item["alt_total"],
                           "tiers": item["tiers"], "alt_tiers": item["alt_tiers"], **self.event_brief(ev)})
            self.save()
        if rs["answers"]:
            for eid, a in rs["answers"].items():
                ev = by_id[eid]
                ev["slot"] = a["slot"]
                if a["slot"] == "core" and ev["cap"] == "brief":
                    ev["cap_override"] = True          # 편집자가 경계 확인에서 핵심으로 정함
                ev["flags"] = [f for f in ev["flags"] if f != "재채점 차이"]
                add_flag(ev, "재채점 확인")
                if a["slot"] == "out" and a.get("auto"):
                    add_flag(ev, "재채점 시 게재")         # 묻지 않고 빠진 채 둔 사건: 검토 ② 누락 점검에 보인다
                elif a["slot"] != "out" and ev.get("note", "").startswith(("점수 미달", "편성 한도", "같은 주체")):
                    ev["note"] = f"재채점 확인으로 게재(1차: {ev['note']})"
            sel.rerank(evs, self.records)
            self.state["counts"] = self.counts()
            sel.write_csv(self.s.selection_path(self.week), evs, self.records, self.cfg)
        self.update_trace()
        self.goto("R1")

    def update_trace(self, d=None):
        """누락 추적(9.5.1): 자료별 단계·사유를 review/{주차}-trace.csv에 쓰고 중요 후보 누락을 state['trace_missing']에 둔다."""
        by_ev = {e["event_id"]: e for e in self.state.get("events") or []}
        more = set()
        for m in (d or {}).get("more") or []:        # 더 볼 거리 항목의 ref는 사건 ID(사건) 또는 doc_id(보류 자료)
            more.update(by_ev[m["ref"]]["doc_ids"] if m.get("ref") in by_ev else [m.get("ref")])
        drops = (((self.pkg.manifest or {}).get("discovery") or {}).get("dropouts")) or []
        rows, missing = trace_mod.build(self.records, self.state.get("fit") or {}, self.state.get("events") or [], more, drops, self.cfg)
        trace_mod.write_csv(self.s.review_path(self.week, "trace.csv"), rows)
        self.state["trace_missing"] = missing
        self.state["metrics"]["trace"] = {"docs": len(rows), "missing": len(missing)}
        return missing

    def event_brief(self, ev):
        """수정 이력에 남기는 사건 요약(편성 규칙을 나중에 다시 맞출 때 쓰는 값)."""
        sc = ev.get("score") or {}
        return {"issue_week": self.week, "event_id": ev["event_id"], "title": ev["title_draft"], "subject": ev["subject"],
                "competitor": ev.get("competitor") or "", "topic": ev.get("primary_topic"), "score": sc.get("total"),
                "score_tiers": sc.get("tiers"), "cap": ev.get("cap"), "cap_reasons": ev.get("cap_reasons") or [],
                "sources": len(ev.get("doc_ids") or []), "flags": list(ev.get("flags") or []),
                "ledger": ev["ledger"]["verdict"]}

    def edit_log(self, rec):
        append_jsonl(self.s.edit_log_path, {"issue_week": self.week, **rec}, self.clock)

    # 사용자 입력 ----------------------------------------------------------------------

    def ask(self):
        text = self.io.read()
        t = (text or "").strip()
        if t in ("중단", "stop"):
            raise Interrupted()
        if t == "처음부터":
            raise Restart()
        return text

    def request(self, review, text):
        self.io.write(text)
        self.log.write(kind="request", review=review, text=text)

    def respond(self, review, resp, valid=True, error=None):
        self.log.write(kind="response", review=review, text=resp, valid=valid, error=error)

    def loop_review(self, review, render_fn, handle):
        """요청 출력 → 응답 → 해석. 해석할 수 없으면 오류 한 줄과 같은 요청을 다시 출력한다. handle(text)이 결과를 돌려주면 끝."""
        while True:
            self.request(review, render_fn())
            text = self.ask()
            try:
                result = handle(text)
            except ReviewError as e:
                self.respond(review, text, False, str(e))
                self.io.write(f"오류: {e}")
                continue
            self.respond(review, text, True)
            return result

    # 검토 요청 ① -----------------------------------------------------------------------

    def step_R1(self):
        evs = self.state["events"]
        if not evs:
            self.log.write(kind="skipped", review="R1", text="사건 없음")
            self.finish_r1(None)
            return

        reasons = rv.review1_reasons(evs, self.records, self.cfg)
        pend = self.state.get("pending_review")
        mode = self.cfg.get("review1_ask", "when_needed")
        if (mode == "never" or (not reasons and mode != "always")) and not (pend and pend["review"] == "R1"):
            # 필요할 때만 묻기(9.2): 보류 사건·중복 의심·경계 동점이 없으면 자동 편성안을 그대로 승인한다.
            # never(사외 프로필, 9.12): 확인할 점이 있어도 묻지 않고 자동 편성안대로 진행하며, 그 내용을 화면과 수정 이력에 남긴다
            self.io.write(rv.render_auto_approved(self.week, self.state["counts"], evs, fingerprint.notice(self.state["fp_changes"]),
                                                  self.cfg, reasons))
            self.log.write(kind="skipped", review="R1", text="자동 승인" + (f"(확인할 점 {len(reasons)}건, review1_ask never)" if reasons
                                                                        else "(묻을 항목 없음)"))
            self.finish_r1({"events": evs, "stats": {"changed": 0, "lifted": 0, "lowered": 0, "ledger_changes": 0},
                            "approved": True, "auto": True, "text": "(자동 승인)", "reasons": reasons})
            return

        def render_fn():
            return rv.render_review1(self.week, self.state["counts"], self.state["events"],
                                     fingerprint.notice(self.state["fp_changes"]), self.cfg, reasons)

        def handle(text):
            parsed = rv.parse_review1(text)
            if parsed["approve"]:
                return {"events": self.state["events"], "stats": {"changed": 0, "lifted": 0, "lowered": 0, "ledger_changes": 0},
                        "approved": True, "text": text}
            return self.r1_apply(text, {})

        if pend and pend["review"] == "R1":      # 상한 확인에서 끊긴 검토 요청 ①: 처음부터 묻지 않고 그 질문에 이어서 답한다
            result = self.r1_apply(pend["text"], pend["answers"])
        else:
            result = self.loop_review("R1", render_fn, handle)
        self.state["pending_review"] = None
        self.finish_r1(result)

    def r1_apply(self, text, answers):
        """검토 요청 ①의 '바꿔서 승인' 응답을 적용한다. 상한 확인이 필요하면 진행 상황을 state에 남기고 한 건씩 묻는다."""
        parsed = rv.parse_review1(text)
        while True:
            new, violations, stats = rv.apply_review1(self.state["events"], parsed["ops"], answers)
            if not violations:
                break
            v = violations[0]
            self.state["pending_review"] = {"review": "R1", "text": text, "answers": dict(answers), "asking": v["event_id"]}
            self.request("R1-cap", rv.render_cap_check(v["label"], v["reason"]))
            while True:
                ans = self.ask()
                try:
                    answers[v["event_id"]] = {1: "keep", 2: "override"}[rv.parse_choice(ans)]
                    self.respond("R1-cap", ans, True)
                    break
                except ReviewError as e:
                    self.respond("R1-cap", ans, False, str(e))
                    self.io.write(f"오류: {e}")
                    self.request("R1-cap", rv.render_cap_check(v["label"], v["reason"]))
        return {"events": new, "stats": stats, "approved": False, "text": text}

    def log_r1_edits(self, before, result):
        """검토 요청 ①의 수정 이력(log/selection-edits.jsonl). 바뀐 사건마다 한 줄, 그대로 승인·자동 승인은 호마다 한 줄."""
        reason = rv.split_reason(result["text"])[1]
        base = {"review": "R1", "response": result["text"].strip(), "reason": reason}
        if result["approved"]:
            self.edit_log(dict(base, action="auto_approve" if result.get("auto") else "approve",
                               published=sum(1 for e in result["events"] if e["slot"] in ("core", "brief")),
                               **({"unasked": result["reasons"]} if result.get("reasons") else {})))
            return
        old = {e["event_id"]: e for e in before}
        for e in result["events"]:
            o = old.get(e["event_id"]) or e
            if (o["slot"], o["rank"], o["ledger"]["verdict"]) == (e["slot"], e["rank"], e["ledger"]["verdict"]):
                continue
            pub = ("core", "brief")
            action = ("lift" if o["slot"] not in pub and e["slot"] in pub else "drop" if o["slot"] in pub and e["slot"] not in pub
                      else "promote" if (o["slot"], e["slot"]) == ("brief", "core") else "demote" if (o["slot"], e["slot"]) == ("core", "brief")
                      else "ledger" if o["ledger"]["verdict"] != e["ledger"]["verdict"] and o["slot"] == e["slot"] else "reorder")
            self.edit_log(dict(base, action=action, auto_slot=e.get("auto_slot"), auto_rank=e.get("auto_rank"),
                               before_slot=o["slot"], before_rank=o["rank"], after_slot=e["slot"], after_rank=e["rank"],
                               ledger_before=o["ledger"]["verdict"], **self.event_brief(e)))

    def finish_r1(self, result):
        if result is not None:
            before = self.state["events"]
            self.log_r1_edits(before, result)
            self.state["events"] = result["events"]
            st = result["stats"]
            self.state["metrics"]["r1"] = {"approved_as_is": int(result["approved"]), "auto_approved": int(bool(result.get("auto"))),
                                           "changed": st["changed"], "lifted": st["lifted"], "lowered": st["lowered"],
                                           "ledger_changes": st["ledger_changes"]}
            self.state["review_log"].append({"review": "①", "at": self.clock(), "response": result["text"].strip(),
                                             "applied": ("자동 승인(묻을 항목 없음)" if result.get("auto") else
                                                         f"변경 {st['changed']}건, 올림 {st['lifted']}건, 내림 {st['lowered']}건")})
            self.log.write(kind="applied", review="R1", stats=self.state["metrics"]["r1"])
            if not result.get("auto"):
                self.io.write("[적용 결과] " + ("자동 편성안 그대로 승인" if result["approved"] else "편성을 바꿔 승인"))
                self.io.write(rv.render_table(self.state["events"]))
            sel.write_csv(self.s.selection_path(self.week), self.state["events"], self.records, self.cfg)
        self.state["counts"] = self.counts()
        self.state["issue_type"] = "현황호" if not self.records else sel.issue_type(self.state["events"], self.cfg)
        self.goto("S6M")

    # S6·S7 ----------------------------------------------------------------------------

    def header_counts(self):
        c = self.state["counts"]
        return {"통과_문서": c["pass_docs"], "게재_사건": len([e for e in self.state["events"] if e["slot"] in ("core", "brief")])}

    # 핵심 기사 이미지 수집(9.8, 2026-12-07) ---------------------------------------------------

    def media_path(self):
        return self.s.data_root / "work" / self.week / "manual" / "media-docs.json"

    def step_S6M(self):
        """편성된 핵심 기사의 자료 중 이미지가 없는 자료를 media-docs.json에 적고 멈춘다(종료 코드 5). 수집기가 그 자료에서 대표 이미지 후보를
        받아 새 패키지를 만들면 resume한다. 기사와 맞는 그림만 S6 모델이 고른다. 한 번뿐이다."""
        m = self.state.get("media")
        if not self.cfg.get("core_media_loop") or not self.records or self.state["issue_type"] == "현황호":
            self.goto("S6")
            return
        if m is None:
            docs = sorted({d for e in self.state["events"] if e["slot"] == "core" for d in e["doc_ids"]
                           if d in self.records and self.records[d]["status"] == "complete" and not self.records[d].get("media")})
            if not docs:
                self.state["media"] = {"status": "none", "docs": []}
                self.goto("S6")
                return
            if self.skip_media:
                self.state["media"] = {"status": "skipped", "docs": docs, "reason": self.skip_media}
                self.step_header("S6M", f"이미지 수집 없이 진행(사유: {self.skip_media})")
                self.goto("S6")
                return
            p = self.media_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"week": self.week, "doc_ids": docs}, ensure_ascii=False, indent=1), encoding="utf-8")
            self.state["media"] = {"status": "waiting", "docs": docs, "revision": self.pkg.doc["revision"]}
            self.step_header("S6M", f"핵심 기사 자료 {len(docs)}건에서 대표 이미지 후보를 받습니다 → {p}")
            self.media_howto()
            raise SupplementWait()
        if m["status"] == "waiting":
            rev = self.pkg.doc["revision"]
            if rev <= m["revision"] and not self.skip_media:
                self.step_header("S6M", f"이미지 수집이 아직 반영되지 않았습니다(패키지 r{rev} 그대로)")
                self.media_howto()
                raise SupplementWait()
            if self.skip_media:
                m.update(status="skipped", reason=self.skip_media)
                self.step_header("S6M", f"이미지 수집 없이 진행(사유: {self.skip_media})")
            else:
                m.update(status="done")
                self.step_header("S6M", f"새 패키지 r{rev} 반영")
        self.goto("S6")

    def media_howto(self):
        weeks = " --weeks 2" if self.pkg.doc.get("window_weeks") == 2 else ""
        self.io.write("\n".join([
            "핵심 기사의 원문에서 대표 이미지 후보를 받습니다. 차례로 실행하세요:",
            f"  1) python -m collector run --issue-week {self.week}{weeks}   (manual/media-docs.json의 자료에서 이미지를 받는다)",
            f"  2) python -m collector package --issue-week {self.week}{weeks}",
            "  3) python -m internal resume",
            "수집을 할 수 없을 때만(네트워크 차단 등) `python -m internal resume --skip-media \"사유\"`로 이미지 없이 진행합니다."]))

    def step_S6(self):
        it = self.state["issue_type"]
        evs = self.state["events"]
        excluded = sum(len(e["doc_ids"]) for e in evs if e["status"] == "EXCLUDE")   # 꼬리말의 '그 밖에 검토한 자료'
        if it == "현황호":
            self.step_header("S6", "생략(게재 사건 없음, 현황호)")
            d = draftmod.status_draft(self.week, {"collected": len(self.records), "pass_docs": self.state["counts"]["pass_docs"],
                                                  "events": self.state["counts"]["events"]}, excluded)
            self.state["failed_gen"] = []
        else:
            self.step_header("S6")
            more, overflow = sel.more_candidates(evs, self.state["fit"], self.records, self.cfg, self.judge)
            self.state["more_overflow"] = overflow
            d, failed = draftmod.generate_draft(self.judge, evs, self.records, self.week, self.cfg, it, self.header_counts(),
                                                more, excluded)
            self.state["failed_gen"] = failed
        d["review_log"] = list(self.state["review_log"])
        save_draft(self.s.draft_path(self.week), d)
        self.goto("S7")

    def step_S7(self):
        d = load_draft(self.s.draft_path(self.week))
        if self.state["issue_type"] == "현황호":
            self.step_header("S7", "생략")
            self.state["warnings"] = []
        else:
            self.step_header("S7")
            d, warns = run_s7(self.judge, d, self.state["events"], self.records, self.cfg, self.state["issue_type"],
                              self.header_counts(), self.state["failed_gen"], self.glossary_data())
            self.state["warnings"] = warns
            glossmod.apply_term_style(d, self.cfg.get("term_style"))      # 업계 표기 통일(2026-12-07): 서브팹 → Sub Fab 등
            # Insight 편집 검토(9.6 작성 기준 3, 2026-12-11): 재생성이 끝난 원고의 Insight를 호 전체로 한 번 더 본다
            reviewed = self.insight_review(d)
            # 글투 다듬기(9.6 11번): S7의 재생성이 끝난 원고를 다듬고(재생성이 덮어쓰지 않게), 경고를 다듬은 문장 기준으로 다시 맞춘다
            if self.humanize(d) or reviewed:
                self.state["warnings"] = self.rewarn(d, warns)
            save_draft(self.s.draft_path(self.week), d)
            # 경쟁사 레이더 초안(9.8, 2026-12-06): 원고를 만드는 단계에서 함께 만든다. 검토 요청 ②와 미리보기에서 레이더가 채워진 채로 보인다
            # (파일 백엔드면 여기서 모델 응답 대기. resume하면 S7을 저장된 응답으로 다시 돌고 레이더 초안만 새로 받는다)
            self.write_radar_template(d)
        self.goto("R2")

    def glossary_data(self):
        """(glossary.yaml의 용어, 공통어). 저장소 루트의 glossary.yaml을 쓰고, data_root가 다르면 복사본을 쓴다."""
        return glossmod.load(self.s.ensure_glossary())

    # 검토 요청 ② -----------------------------------------------------------------------

    def image_map(self, d):
        """핵심 기사별 대표 이미지 후보 {articles 인덱스: 후보 목록}. 이미지 묶음이 없으면 후보가 없다."""
        by_id = {e["event_id"]: e for e in self.state["events"]}
        return {i: draftmod.image_candidates(by_id[a["event_id"]], self.records, self.cfg)
                for i, a in enumerate(d["articles"]) if a["slot"] == "core"}

    def fix_swapped_images(self, d, swaps):
        """검토 요청 ②에서 바꾼 이미지의 설명을 모델로 새로 쓴다. 실패하면 후보의 대체 텍스트를 줄여 쓰고 알린다."""
        for i, cand in swaps:
            cap = draftmod.gen_image_caption(self.judge, d["articles"][i], cand, self.cfg)
            if not cap:
                cap = checks.strip_urls((cand["alt"] or cand["caption"] or "이미지")[: self.cfg["image_caption_chars"]])[0]
                self.io.write(f"오류: {i + 1}번째 기사의 이미지 설명 자동 작성에 실패해 원문 설명을 줄여 넣었습니다. 발송 전에 확인하세요.")
            d["articles"][i]["image"]["caption"] = cap

    def final_warnings(self, d):
        """② 적용 뒤 원고를 다시 검사한다(모델 호출 없음)."""
        if self.state["issue_type"] == "현황호":
            return []
        by_id = {e["event_id"]: e for e in self.state["events"]}
        warns = checks.autofix(d, self.records)
        terms, common = self.glossary_data()       # F로 항목을 빼면 쓰지 않게 된 용어가 있을 수 있어 목록을 다시 만든다(모델 호출 없음)
        d["glossary"] = glossmod.build_glossary(d, terms, [g for g in d.get("glossary") or [] if g["source"] != "glossary"])
        for tgt, kind, msg in checks.hard_violations(d, by_id, self.records, self.cfg, self.state["issue_type"]):
            warns.append({"scope": "머리부" if tgt[0] == "header" else "기사", "quote": "", "kind": kind, "message": msg, "fix": None})
        warns += checks.soft_warnings(d, by_id, self.records, self.cfg, self.state["issue_type"])
        return checks.number_ids(warns)

    def insight_review(self, d):
        """MTC AX Insight 편집 검토(9.6 작성 기준 3, 2026-12-11): 모델이 이번 호 Insight 전체를 보고 유지·다시 쓰기·빼기·새로 쓰기를
        정한다. 새 문장은 S7 기준으로 확인해 어기면 원래 상태를 둔다. 설정 insight_review(기본 true)로 끈다. 결과는 진행 상태에 남는다."""
        if not self.cfg.get("insight_review", True):
            return False
        from .insight_review import review_insights
        st = review_insights(self.judge, d, self.state["events"], self.records, self.cfg)
        self.state["insight_review"] = {**{k: st[k] for k in ("asked", "changed", "dropped", "failed")},
                                        "rejected": [f"{k}: {why}" for k, why in st["rejected"]]}
        if st["failed"]:
            self.io.write("오류: Insight 편집 검토 자동 작성에 실패해 Insight를 그대로 둡니다.")
        elif st["asked"]:
            msg = f"Insight 편집 검토: {st['asked']}건 중 다시·새로 씀 {st['changed']}건, 뺌 {st['dropped']}건"
            if st["rejected"]:
                msg += f", 검사에 걸려 원래대로 둔 것 {len(st['rejected'])}건(" + ", ".join(f"{k} {w}" for k, w in st["rejected"][:5]) + ")"
            self.io.write(msg)
        return st["changed"] + st["dropped"] > 0

    def humanize(self, d):
        """원고 글투 다듬기(9.6 작성 기준 11번, humanizer 단계): 원고 전체를 모델이 한 번에 다듬는다. 숫자·영문 표기·꼬리표·글자 수를
        어긴 칸은 원래 문장을 둔다. 설정 humanize_pass(기본 true)로 끈다. 결과는 진행 상태 humanize에 남는다."""
        if not self.cfg.get("humanize_pass", True):
            return False
        from .humanize import humanize_draft
        st = humanize_draft(self.judge, d, self.cfg)
        self.state["humanize"] = {"asked": st["asked"], "changed": st["changed"], "failed": st["failed"],
                                  "rejected": [f"{k}: {why}" for k, why in st["rejected"]]}
        msg = f"글투 다듬기: {st['asked']}칸 중 {st['changed']}칸 고침"
        if st["rejected"]:
            msg += f", 검사에 걸려 원래 문장을 둔 칸 {len(st['rejected'])}개(" + ", ".join(f"{k} {w}" for k, w in st["rejected"][:5]) + ")"
        if st["failed"]:
            msg = "오류: 글투 다듬기 자동 작성에 실패해 원고를 그대로 둡니다."
        self.io.write(msg)
        return st["changed"] > 0

    def rewarn(self, d, old):
        """다듬은 원고 기준 경고: 인용 구간이 아직 원고에 있는 기존 경고(재생성 알림 등) + 다시 검사한 경고(같은 범위·인용은 하나만)."""
        text = json.dumps(d, ensure_ascii=False)
        again = {"숫자", "기업명", "숫자 표기", "출처 발행처", "검색어"}       # final_warnings가 다시 검사하는 종류는 새 결과만 쓴다
        keep = [w for w in old if w.get("kind") not in again
                and (not w.get("quote") or json.dumps(w["quote"], ensure_ascii=False)[1:-1] in text)]
        seen = {(w["scope"], w.get("quote")) for w in keep}
        new = [w for w in self.final_warnings(d) if (w["scope"], w.get("quote")) not in seen]
        return checks.number_ids([{k: v for k, v in w.items() if k != "id"} for w in keep + new])

    def swap_more(self, d, swaps, waiting):
        """검토 요청 ②의 F3=X2: 더 볼 거리 항목을 대기 후보로 바꾸고 그 한 줄을 모델로 새로 쓴다(s6_more, 같은 규칙·검사).
        자동 작성이 실패하면 대표 주장·제목을 줄여 넣고 알린다."""
        for n, x in sorted(swaps.items()):
            m, bad = draftmod.gen_more(self.judge, waiting[x - 1], self.records, self.cfg)
            if bad:
                self.io.write(f"오류: F{n}을 X{x}로 바꾸면서 한 줄 자동 작성에 실패해 제목을 줄여 넣었습니다. 발송 전에 확인하세요.")
            d["more"][n - 1] = m

    def rewrite_summary(self, d, instruction):
        user = ("[현재 총론]\n" + d["summary"] + "\n[편집자 입력]\n" + instruction + "\n[글자 수 범위]\n"
                + json.dumps(self.cfg["summary_chars"]) + "\n"
                + "[총론에 담을 핵심 기사]\n" + json.dumps(draftmod.summary_core_titles(d["articles"]), ensure_ascii=False) + "\n"
                + "\n".join(f"[기사] {a['title']}: {a['body']}" for a in d["articles"])
                + "\n" + "\n".join(f"[더 볼 거리] {m['line']}" for m in d.get("more") or []))
        try:
            r = self.judge.ask("s6_summary", user, SUMMARY_SCHEMA)
        except AutoJudgeFailed:
            self.io.write("오류: 총론 자동 수정에 실패해 기존 초안을 유지합니다.")
            return d["summary"]
        return checks.strip_urls(r["summary"])[0].strip()

    def step_R2(self):
        d = load_draft(self.s.draft_path(self.week))
        warns = self.state["warnings"]
        missing = self.update_trace(d)          # 더 볼 거리까지 정해진 뒤의 누락 점검(사외 프로필에서도 보인다)
        self.save()

        if self.state["issue_type"] != "현황호" and "humanize" not in self.state and self.cfg.get("humanize_pass", True):
            # 글투 다듬기 단계(9.6 11번) 이전에 만든 호: 여기서 한 번 다듬고 경고를 다시 계산한다(모델 호출은 다듬기 한 번뿐)
            if self.humanize(d):
                warns = self.state["warnings"] = self.rewarn(d, warns)
            else:
                self.state.setdefault("humanize", {"asked": 0, "changed": 0, "failed": False, "rejected": []})
            save_draft(self.s.draft_path(self.week), d)
            self.save()
        elif self.state["issue_type"] != "현황호":
            # 경고를 지금 원고 기준으로 다시 맞춘다(모델 호출 없음): 이미 고쳐진 인용 구간은 빠지고, 새 검사(숫자 표기 깨짐 등)가 더해진다
            warns = self.state["warnings"] = self.rewarn(d, warns)
            self.save()
        # S7에서 만들지 못한 호(2026-12-06 이전 상태에서 이어 온 호)는 여기서 레이더 초안을 만든다(이미 있으면 그대로)
        radar = self.write_radar_template(d) if self.state["issue_type"] != "현황호" else None
        # 더 볼 거리 대기 후보(F3=X2로 교체, 2026-12-06): S6과 같은 후보·묶음(저장된 응답)에서 실리지 않은 것
        waiting = [] if self.state["issue_type"] == "현황호" else sel.more_waiting(
            self.state["events"], self.state["fit"], self.records, self.cfg, self.judge,
            [m["ref"] for m in d.get("more") or []], self.cfg.get("more_waiting_max", 12))
        # 실을지 확인할 후보(K, 2026-12-13): 게재 하한 바로 아래·당사·경쟁사·여러 매체 보류 소식. 검토 ①을 묻지 않는 사외에서도 한 번은 보인다
        cands = [] if self.state["issue_type"] == "현황호" else sel.review2_candidates(
            self.state["events"], self.state["fit"], self.records, self.cfg, self.judge, [m["ref"] for m in d.get("more") or []])

        def render_fn():
            text = rv.render_review2(self.week, d, warns, self.cfg, self.image_map(d), missing, waiting, cands)
            if radar:   # 레이더 초안 요약(9.8): 검토 ②에서 머리부·제목과 함께 본다. 고칠 칸은 radar.yaml에서 고친다
                text += "".join(f"\n[이미지 확인] {x}" for x in self.image_notices(d))
                text += "\n" + self.radar_summary(radar, closing="이상한 칸이 있으면 위 파일에서 고칩니다(고치지 않으면 AI 초안대로 실립니다).")
            return text

        def handle(text):
            res = rv.parse_review2(text)
            if res["K"]:
                bad = [k for k in res["K"] if not 1 <= k <= len(cands)]
                if bad:
                    raise rv.ReviewError(f"K{bad[0]}: 실을지 확인할 후보가 없습니다." + (f" K1~K{len(cands)} 중에서 고르세요." if cands else ""))
                return res, text
            rv.validate_review2(res, d, warns, self.cfg, self.image_map(d), waiting)
            return res, text

        pend = self.state.get("pending_review")
        if pend and pend["review"] == "R2":      # B 재수정 확인에서 끊김: ② 응답은 이미 적용돼 있으므로 그 질문에 이어서 답한다
            text, stats, instruction, b_rev = pend["text"], pend["stats"], pend["instruction"], pend["c_rev"]
        else:
            res, text = self.loop_review("R2", render_fn, handle)
            if res["K"]:
                self.promote_candidates(res["K"], cands, text)
                return
            stats = rv.apply_review2(d, res, warns, self.image_map(d))
            self.fix_swapped_images(d, stats.pop("image_swaps"))
            self.swap_more(d, stats.pop("more_swaps"), waiting)
            instruction, b_rev = stats["b_revise"], 0
            save_draft(self.s.draft_path(self.week), d)
        while instruction is not None:
            self.state["pending_review"] = {"review": "R2", "text": text, "stats": stats, "instruction": instruction, "c_rev": b_rev}
            new = self.rewrite_summary(d, instruction)
            self.request("R2-B", rv.render_b_confirm(new))
            while True:
                ans = self.ask()
                try:
                    kind, val = rv.parse_b_confirm(ans)
                    self.respond("R2-B", ans, True)
                    break
                except ReviewError as e:
                    self.respond("R2-B", ans, False, str(e))
                    self.io.write(f"오류: {e}")
                    self.request("R2-B", rv.render_b_confirm(new))
            b_rev += 1
            d["summary"] = new
            d["summary_candidates"] = [new] + [c for c in d["summary_candidates"] if c != new]
            instruction = None if kind == "approve" else val
            self.state["pending_review"] = None if instruction is None else {
                "review": "R2", "text": text, "stats": stats, "instruction": instruction, "c_rev": b_rev}
            save_draft(self.s.draft_path(self.week), d)
        self.state["pending_review"] = None
        self.state["warnings"] = self.final_warnings(d)
        prev = self.state["metrics"].get("r2")
        merged = {**stats, "b_revisions": b_rev}
        if prev:    # 발송 확인에서 ②로 돌아온 경우: 지표를 누적한다(제목 변경은 기사 단위로 한 번만 센다)
            ids = sorted(set(prev["d_ids"]) | set(stats["d_ids"]))
            merged.update(A_custom=prev["A_custom"] or stats["A_custom"], B_custom=prev["B_custom"] or stats["B_custom"],
                          b_revisions=prev["b_revisions"] + b_rev, d_ids=ids, d_changed=len(ids), e_total=prev["e_total"],
                          e_fix=prev["e_fix"] + stats["e_fix"], e_keep=prev["e_keep"] + stats["e_keep"],
                          f_removed=prev.get("f_removed", 0) + stats["f_removed"],
                          g_edited=prev.get("g_edited", 0) + stats["g_edited"])
        self.state["metrics"]["r2"] = merged
        d["review_log"].append({"review": "②", "at": self.clock(), "response": text.strip(),
                                "applied": f"A·B 확정, B {'수정 ' + str(b_rev) + '회' if b_rev else '승인'}, "
                                           f"제목 변경 {stats['d_changed']}건, 경고 수정 {stats['e_fix']}건·유지 {stats['e_keep']}건"})
        save_draft(self.s.draft_path(self.week), d)
        self.log.write(kind="applied", review="R2", stats=self.state["metrics"]["r2"])
        self.io.write(f"[적용 결과] 호 타이틀: {d['issue_title']}")
        self.io.write(f" 한 줄 요약(총론): {d['summary']}")
        self.io.write(f" 이번 주 한 방: {d['punch']['big'] if d.get('punch') else '없음'} / 새 용어 풀이 {len(rv.new_terms(d))}건 / 제목 변경 {stats['d_changed']}건 / "
                      f"경고 수정 {stats['e_fix']}건 · 유지 {stats['e_keep']}건")
        self.goto("R3")

    def promote_candidates(self, picks, cands, text):
        """검토 ②의 K(2026-12-13): 실을지 확인할 후보를 핵심·단신으로 올리고 원고 단계(S6)부터 다시 한다.
        보류 묶음이면 묶음의 자료를 한 사건으로 합친다(같은 소식이 더 볼 거리에 다시 나오지 않게). 편성 규칙은 검토 ①과 같다
        (apply_review1, 핵심으로 올리면 게재 상한을 넘겨도 편집자 판단으로 본다). 바꾼 내용은 수정 이력에 남는다."""
        evs = copy.deepcopy(self.state["events"])
        ops, absorbed, names = [], [], []
        for k, slot in sorted(picks.items()):
            c = cands[k - 1]
            e = next(x for x in evs if x["event_id"] == c["event_id"])
            if e["kind"] == "hold_doc" and len(c["doc_ids"]) > 1:
                others = [x for x in evs if x is not e and x["kind"] == "hold_doc" and set(x["doc_ids"]) <= set(c["doc_ids"])]
                absorbed += [x["event_id"] for x in others]
                evs = [x for x in evs if x not in others]
                e["doc_ids"] = sorted(set(e["doc_ids"]) | set(c["doc_ids"]))
            ops.append((e["event_id"], {"core": "핵심", "brief": "단신"}[slot]))
            names.append(f"K{k}={'핵심' if slot == 'core' else '단신'} {c['title'][:30]}")
        rows, holds, outs = rv.display_lists(evs)
        ref = {e["event_id"]: str(i) for i, e in enumerate(rows, 1)}
        ref.update({e["event_id"]: f"H{i}" for i, e in enumerate(holds, 1)})
        ref.update({e["event_id"]: f"X{i}" for i, e in enumerate(outs, 1)})
        new, _viol, stats = rv.apply_review1(evs, [("set", ref[eid], v) for eid, v in ops],
                                             {eid: "override" for eid, v in ops if v == "핵심"})
        for eid, v in ops:
            self.edit_log({"review": "R2", "action": "promote", "event_id": eid, "slot": v, "response": text.strip(),
                           "reason": rv.split_reason(text)[1], "absorbed": absorbed})
        self.state["events"] = new
        self.state["counts"] = self.counts()
        self.state["issue_type"] = sel.issue_type(new, self.cfg)
        sel.write_csv(self.s.selection_path(self.week), new, self.records, self.cfg)
        self.state["review_log"].append({"review": "②", "at": self.clock(), "response": text.strip(),
                                         "applied": f"실을지 확인할 후보 올림 {len(ops)}건 → 원고를 다시 씀"})
        self.log.write(kind="applied", review="R2", stats={"promoted": len(ops), "absorbed": len(absorbed)})
        self.state["pending_review"] = None
        self.io.write("[적용 결과] " + ", ".join(names) + " — 편성을 바꿔 원고를 다시 씁니다(검토 ②가 다시 뜹니다)")
        self.io.write(rv.render_table(new))
        self.goto("S6")

    # 발송 확인 -------------------------------------------------------------------------

    # 경쟁사 레이더 입력(설계서 9.8): 편집자가 기사별 영역·단계를 적는 파일 ------------------------------------

    def radar_path(self):
        return self.s.review_path(self.week, "radar.yaml")

    def theme_has_overview(self):
        return bool(render.load_themes().get(self.cfg.get("newsletter_theme", "A"), {}).get("overview"))

    def write_radar_template(self, d):
        """레이더를 쓰는 테마(S6 등)이고 입력 파일이 없으면 틀을 만든다(설계서 9.8, 2026-12-03 확정, 2026-12-06 S7로 앞당김).
        S7 끝에서 만들고, 발송 확인(R3)에서는 파일이 없을 때만(이전 상태에서 이어 온 경우) 만든다.
        칩메이커 기사는 모델이 쓴 초안(area·stage·company)을 미리 채우고 이유·근거를 주석으로 단다. 편집자는 특이사항만 고친다.
        모델 판정이 실패한 기사는 빈 칸으로 남긴다. 반환: 경로 또는 None."""
        path = self.radar_path()
        if not self.theme_has_overview():
            return path if path.exists() else None
        if path.exists():
            if self.radar_matches(path, d):
                return path
            self.discard_radar("이번 원고의 기사 번호와 맞지 않음")
        by_id = {e["event_id"]: e for e in self.state["events"]}
        drafts = {}
        if self.cfg.get("radar_draft", True) and self.judge is not None:
            from .radar import draft_radar
            drafts = draft_radar(self.judge, d, self.state["events"], self.records)      # 파일 백엔드면 여기서 Pending
        self.state["radar_draft"] = {k: v for k, v in drafts.items() if v}
        self.state["radar_missing"] = [k for k, v in drafts.items() if v is None]
        codes = " · ".join(f"{k} {n}" for k, n in render.AREAS + (render.AREA_FABWIDE,))
        stages = " · ".join(f"{k} {v[0]}({v[3]})" for k, v in render.STAGES.items())
        lines = ["# 경쟁사 레이더 입력(설계서 9.8). 칩메이커 기사(chipmaker: true)만 레이더에 나온다.",
                 "# 칩메이커 기사의 area·stage·company는 AI가 판정 기준대로 채운 초안이다. 소식지를 검토하다가 이상한 칸만 고치고 발송 확인에서 1을 고른다.",
                 "# 비어 있는 칸은 AI 판정이 실패한 기사다. 채우지 않으면 그 기사는 레이더에서 빠진다.",
                 f"# area: {codes} (기본에 없는 영역이면 이름을 글로, 예: 환경·안전)",
                 f"# stage: {stages}. 채점 성숙도(아래 주석)와 어긋나지 않게 정한다.",
                 "# company: 표에 보일 이름(비우면 경쟁사 목록 이름 → 사건 주체). 기사 본문 표기와 맞춘다(예: SK하이닉스).",
                 "# 판정 기준: 설계서 9.8 '경쟁사 레이더'의 영역·단계 판정 기준(한 기사는 한 칸, 가장 앞선 단계 하나). 작성 예: docs/samples/radar-2026-W48.yaml"]
        n = 0
        for a in d["articles"]:
            if a["slot"] not in ("core", "brief"):
                continue
            n += 1
            ev = by_id.get(a["event_id"], {})
            chip = bool(ev.get("competitor")) or ev.get("primary_topic") == "T1_CHIPMAKER"
            mat = (ev.get("score") or {}).get("maturity") or "-"
            dr = drafts.get(a["event_id"])
            note = [f"# AI 초안: {dr['reason']} (근거 {', '.join(dr['evidence_ids'][:3])})"] if dr else (
                ["# AI 초안 실패: 직접 채우거나 비워 두면 레이더에서 빠진다"] if a["event_id"] in drafts else [])
            q = lambda v: '"' + str(v).replace('"', "'") + '"' if v else ""
            lines += ["", f"# {n:02d} {a['title']}", f"# 채점 성숙도: {mat}", *note,
                      f"{a['event_id']}:", f"  chipmaker: {'true' if chip else 'false'}",
                      f"  area: {q(dr['area']) if dr else ''}".rstrip(), f"  stage: {dr['stage'] if dr else ''}".rstrip(),
                      f"  company: {q(dr['company']) if dr else ''}".rstrip()]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def radar_matches(self, path, d):
        """레이더 입력 파일이 이번 원고의 게재 기사를 모두 담고 있는가(2026-12-13). 처음부터 다시 하거나 편성을 바꾸면 사건 번호가
        달라져 옛 파일의 칸이 새 기사와 맞지 않는다(W51 시험: 레이더가 '칩메이커 기사 없음'으로 나옴). 파일을 읽을 수 없으면
        편집자가 고치던 중일 수 있으니 그대로 둔다."""
        try:
            have = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            return True
        return all(a["event_id"] in have for a in d["articles"] if a["slot"] in ("core", "brief"))

    def discard_radar(self, why):
        """이전 레이더 입력 파일을 {주차}-radar.yaml.bak으로 옮긴다. 편집자가 고친 값은 .bak에 남고, 레이더 초안은 다음 원고 단계에서 새로 만든다."""
        path = self.radar_path()
        if not path.exists():
            return
        bak = path.with_name(path.name + ".bak")
        path.replace(bak)
        self.io.write(f"이전 레이더 입력 파일을 {bak.name}(으)로 옮겼습니다({why}). 레이더 초안을 새로 만듭니다.")
        self.log.write(kind="radar_discarded", review="-", text=why)

    def radar_summary(self, path, closing="이상한 칸이 있으면 위 파일에서 고친 뒤 아래에서 1을 고르세요. 그대로 두면 AI 초안대로 발송본에 실립니다."):
        """검토 요청 ②와 발송 확인에서 보여 주는 레이더 초안 요약: 칩메이커 기사마다 회사 · 영역 · 단계 — 이유. 빈 칸(판정 실패)은 경고."""
        over = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        rows, missing = [], []
        arts = [x for x in load_draft(self.s.draft_path(self.week))["articles"] if x["slot"] in ("core", "brief")]
        for n, a in enumerate(arts, 1):
            v = over.get(a["event_id"]) or {}
            if not v.get("chipmaker"):
                continue
            if v.get("area") and v.get("stage") in render.STAGES:
                why = (self.state.get("radar_draft") or {}).get(a["event_id"], {}).get("reason", "")
                rows.append(f"  {n:02d} {v.get('company') or '-'} · {render.area_label(v['area'])} · {render.STAGES[v['stage']][0]}"
                            + (f" — {why}" if why else ""))
            else:
                missing.append(f"{n:02d}")
        out = [f"경쟁사 레이더 초안(AI): {path}"] + (rows or ["  (칩메이커 기사 없음)"])
        if missing:
            out.append(f"⚠ 레이더 칸이 비어 있는 칩메이커 기사: {', '.join(missing)} — 채우지 않으면 레이더에서 빠집니다")
        out.append(closing)
        return "\n".join(out)

    def apply_radar(self, d):
        """입력 파일의 값(빈 칸 제외)을 원고 기사에 입힌다(원고 파일은 고치지 않는다). 알 수 없는 단계 코드는 오류."""
        path = self.radar_path()
        if not path.exists():
            return d
        over = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for a in d["articles"]:
            for k, v in (over.get(a["event_id"]) or {}).items():
                if k in ("area", "stage", "company", "chipmaker") and v not in (None, ""):
                    if k == "stage" and v not in render.STAGES:
                        raise ValueError(f"{path.name}: {a['event_id']}의 stage '{v}'는 {'/'.join(render.STAGES)} 가운데 하나여야 합니다")
                    a[k] = v
        return d

    def step_R3(self):
        d = load_draft(self.s.draft_path(self.week))
        radar = self.write_radar_template(d)
        if radar:
            self.io.write(self.radar_summary(radar))
        sources = len({c for a in d["articles"] for c in a["credits"]})
        placeholders = checks.placeholder_hits(d)
        layout = []
        if self.state["issue_type"] != "현황호":      # 레이아웃 규칙 점검(9.8, 2026-12-07): 발송본을 미리 그려 S6 기본 규칙을 확인한다
            dd, ctx = self.newsletter_ctx(copy.deepcopy(d), self.issue_note())
            layout = render.build_all(dd, ctx).get("layout") or []

        def render_fn():
            return rv.render_review3(self.week, {
                "title": d["issue_title"], "summary": d["summary"], "summary_len": len(d["summary"]),
                "core": sum(a["slot"] == "core" for a in d["articles"]), "brief": sum(a["slot"] == "brief" for a in d["articles"]),
                "body_len": checks.body_total(d), "body_max": self.cfg["issue_body_max"], "sources": sources,
                "warnings": len(self.state["warnings"]), "placeholders": placeholders, "layout": layout,
                "notices": checks.level_notices(d, self.state["events"], self.cfg) + self.image_notices(d)})

        choice = self.loop_review("R3", render_fn, lambda text: rv.parse_review3(text, placeholders, layout))
        d["review_log"].append({"review": "발송 확인", "at": self.clock(), "response": str(choice),
                                "applied": "발송본 생성·확정" if choice == 1 else "검토 ②로 돌아감"})
        save_draft(self.s.draft_path(self.week), d)
        self.goto("S8" if choice == 1 else "R2")

    # S8 ---------------------------------------------------------------------------------

    def status_rows(self):
        fit = self.state["fit"]
        rows = []
        for t in TOPICS:
            direct = sum(1 for f in fit.values() if f["decision"] == "ADVANCE" and (f.get("stage2") or f["stage1"])["fit"][t] == "2")
            rows.append((TOPIC_NAME[t], f"직접 해당 {direct}건"))
        return rows

    def reason_note(self):
        if not self.records:
            return "이번 주 사외 수집에서 완결된 자료가 없었습니다."
        evs = self.state["events"]
        n = lambda f: sum(1 for e in evs if f(e))
        parts = [f"수집 {len(self.records)}건"]
        for label, cond in (("판단 보류", lambda e: e["slot"] == "hold"), ("1단계 제외", lambda e: e["kind"] == "excluded_doc"),
                            ("재전재·중복", lambda e: e["ledger"]["verdict"] == "SAME_NO_CHANGE"),
                            ("점수 미달·편성 한도 밖", lambda e: e["kind"] == "event" and e["slot"] == "out"
                             and e["ledger"]["verdict"] != "SAME_NO_CHANGE" and e["status"] == "PASS")):
            if n(cond):
                parts.append(f"{label} {n(cond)}건")
        return ", ".join(parts) + "."

    def load_image(self, media_ref):
        """발송본에 넣을 이미지: (원본 바이트, 발행처). 이미지 묶음이 없거나 항목이 없으면 None."""
        doc_id, _, mid = media_ref.partition("#")
        rec = self.pkg.records.get(doc_id)
        m = next((x for x in (rec or {}).get("media") or [] if x["id"] == mid), None)
        data = self.pkg.image_bytes(m["file"]) if m else None
        if not data:
            return None
        pub = publisher_name(rec["publisher"]) or rec["publisher"]
        ko = core_images.localized_file(self.s.data_root, self.week, media_ref)      # 그림 속 글자를 한국어로 옮긴 판(9.8, 2026-12-28)
        return (ko.read_bytes(), f"{pub} · {core_images.LOCALIZED_NOTE}") if ko else (data, pub)

    def image_notices(self, d):
        return core_images.notices(d, self.state["events"], self.records, self.cfg, self.s.data_root, self.week)

    def corrections(self):
        p = self.s.review_path(self.week, "corrections.json")
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []

    def newsletter_ctx(self, d, note=""):
        """발송본을 그리는 데 쓰는 ctx(S8·발송 확인 공통). 반환: (레이더 값을 입힌 원고, ctx)"""
        it = self.state["issue_type"]
        pub = len([e for e in self.state["events"] if e["slot"] in ("core", "brief")])
        corrections = self.corrections()
        ctx = {"issue_week": self.week, "period": render.period_text(self.pkg.doc["window_start"], self.pkg.doc["window_end_exclusive"]),
               "issue_type": it, "counts": {"pass_docs": self.state["counts"]["pass_docs"], "published": pub},
               "events": self.state["events"], "status_rows": self.status_rows() if it == "현황호" else [],
               "corrections": corrections, "note": note, "newsletter_name": self.cfg["newsletter_name"],
               "newsletter_tagline": self.cfg["newsletter_tagline"], "newsletter_team": self.cfg["newsletter_team"],
               "newsletter_publisher": self.cfg.get("newsletter_publisher", ""), "newsletter_schedule": self.cfg.get("newsletter_schedule", ""),
               "theme": self.cfg.get("newsletter_theme", "A"),
               "period_short": render.period_short(self.pkg.doc["window_start"], self.pkg.doc["window_end_exclusive"]),
               "issue_no": metrics.issue_number(self.s.pilot_csv, self.week), "n_docs": len(self.records)}
        ctx["competitors"] = [c["name"] for c in self.cfg.get("competitors") or []]
        ctx["competitor_list"] = self.cfg.get("competitors") or []      # 누적 레이더 행 이름 맞추기(별칭)
        ctx["own_company"] = self.cfg.get("own_company") or None       # 레이더 당사 행(9.8, 2026-12-03)
        ctx["radar_rows"] = self.cfg.get("radar_rows") or None       # 누적 레이더 고정 행(2026-12-14)
        ctx["own_row_shade"] = self.cfg.get("own_row_shade", "")     # 레이더: 이번 주 소식 없는 경쟁사
        d = self.apply_radar(d)                                                          # 레이더 입력(review/{week}-radar.yaml)
        from .radar import load_history, save_history
        ctx["glossary_full"] = glossmod.load_full(self.s.ensure_glossary())
        ctx["term_style"] = self.cfg.get("term_style") or {}
        ctx["newsletter_file_name"] = self.cfg.get("newsletter_file_name")         # 메일 첨부 HTML 이름(2026-12-07)
        ctx["radar_history"] = load_history(self.s.radar_ledger_path)                   # 누적 레이더(9.8, 2026-12-06): 지난 호까지의 칸
        ctx["source_links"] = bool(self.cfg.get("newsletter_source_links", False))     # 출처 원문 링크(설계서 9.8)
        ctx["doc_urls"] = {k: r.get("source_url") or "" for k, r in self.records.items()}
        ctx["missed_docs"] = render.missed_docs(self.records)      # 지난주 놓친 소식 주석(9.8, 2026-12-28)
        ctx.update(image_loader=self.load_image, image_max_kb=self.cfg["image_max_kb"], newsletter_from=self.cfg.get("newsletter_from", ""),
                   read_chars_per_min=self.cfg.get("read_chars_per_min", 500))
        return d, ctx

    def issue_note(self):
        it = self.state["issue_type"]
        if it == "축약호":
            return "게재 가능 사건이 3건 미만이거나 핵심 자격 사건이 없어 축약해 발행합니다."
        return self.reason_note() if it == "현황호" else ""

    def step_S8(self):
        self.step_header("S8")
        from .radar import save_history
        d = load_draft(self.s.draft_path(self.week))
        d, ctx = self.newsletter_ctx(d, self.issue_note())
        built = render.build_all(d, ctx)
        if built.get("layout"):      # 레이아웃 규칙(9.8, 2026-12-07): 발송 확인에서 막지만 S8도 한 번 더 막는다
            raise RuntimeError("발송본이 레이아웃 규칙을 지키지 않아 만들지 않았습니다: "
                               + "; ".join(f"[{p['rule']}] {p['message']}" for p in built["layout"][:10]))
        left = checks.placeholder_hits(d, built["text"])     # 마지막 차단: 완성된 발송본에도 가상·견본 흔적이 없어야 한다
        if left:
            raise RuntimeError("발송본에 가상·견본 데이터 흔적이 있어 만들지 않았습니다: "
                               + ", ".join(f"{h['scope']} '{h['quote']}'" for h in left[:10]))
        out = self.s.out_dir(self.week)
        out.mkdir(parents=True, exist_ok=True)
        html_name = render.html_file_name(self.week, self.cfg.get("newsletter_file_name"))
        (out / html_name).write_text(built["html_preview"], encoding="utf-8")       # 소식지 HTML(이미지를 data URI로 내장). 이름 예: [W48] 글로벌 FAB 제조 AX Weekly News.html
        (out / "newsletter.txt").write_text(built["text"], encoding="utf-8")
        (out / "newsletter.eml").write_bytes(render.build_eml(d, ctx, built).as_bytes())     # 기본 발송 파일: 편집자가 열어 수신자를 넣고 보낸다
        # 발송 확정: 이번 호에서 확정한 새 용어(모델 제안·편집자 입력)를 glossary.yaml에 덧붙인다(주석·순서 보존)
        new_terms = [(g["term"], g["meaning"]) for g in d.get("glossary") or [] if g["source"] != "glossary" and g.get("meaning")]
        if new_terms:
            glossmod.append_terms(self.s.ensure_glossary(), new_terms, self.week)
        glossmod.append_full_names(self.s.ensure_glossary(), [(g["term"], g["full"]) for g in d.get("glossary") or [] if g.get("full")])
        if render.load_themes().get(ctx["theme"], {}).get("radar_style") == "cumulative":
            save_history(self.s.radar_ledger_path, self.week, built.get("radar_entries") or [])   # 이번 호 레이더 칸을 누적 대장에
        entries = ev_mod.load_ledger(self.s.ledger_path)
        ev_mod.save_ledger(self.s.ledger_path, ev_mod.update_ledger(entries, self.state["events"], self.week, ctx["corrections"]))
        row = metrics.build_row(self.state, self.pkg.doc, self.log, str(self.s.config.get("config_version", "")))
        row.update({"fp_" + k: v for k, v in self.state["fingerprint"].items()})
        metrics.upsert_row(self.s.pilot_csv, row)
        self.goto("DONE")
        self.io.write(f"소식지: {out / html_name} (메일 초안 {out / 'newsletter.eml'})")
