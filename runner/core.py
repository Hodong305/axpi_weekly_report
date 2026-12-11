"""주간 실행기(설계서 9.13). 기존 명령(python -m collector …, python -m internal …)을 차례로 부르고 상태를 남긴다.

- 주차 잠금: work/{주차}/runner.lock(PID). 살아 있는 실행이 있으면 시작하지 않는다.
- 상태: work/{주차}/runner-state.json. 단계·탐색 작업(모델×주제)·패키지 revision·manifest 해시·사내 종료 코드·발행 기록.
- 탐색 작업은 탐색 완료 검사(collector.discovery)의 상태로 판정하고, 완료되지 않은 작업만 다시 돌린다(작업당 max_attempts회).
- 사내 단계 종료 코드: 0 완료 · 2 중단 · 3 모델 응답 대기 · 4 편집자 응답 대기 · 5 보강 수집(실행기가 보강 루프를 1회 돈다).
- 패키지 고정: 사내 단계를 시작한 패키지 revision·manifest SHA-256을 남기고, 실행기가 만들지 않은 revision 변경은 멈춘다.
- 중복 발송 방지: 사외 package --send는 sent-r{n}.json, 화요일 발행은 out_internal/{주차}/published.json으로 한 번만.
실행기는 편집 판단(검토 요청의 답)을 대신하지 않는다. 답이 필요한 곳에서 멈추고 무엇을 기다리는지 남긴다."""
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml

from collector import discovery
from collector.candidates import candidate_scope, load_candidate_files, save_candidate_attempt
from collector.ref import KST, weekly_window
from collector.settings import PROMPT_TOPICS, file_name, load_settings

from . import providers

LOCAL_FILE = "runner.local.yaml"
EXIT = {"done": 0, "stopped": 2, "wait_search": 3, "wait_model": 3, "wait_editor": 4, "wait_approval": 6, "locked": 7}


class Stop(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def now():
    return datetime.now(KST).isoformat(timespec="seconds")


def sha_file(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def load_local(root):
    p = Path(root) / LOCAL_FILE
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


class Lock:
    def __init__(self, path):
        self.path = Path(path)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                pid = int(self.path.read_text().split()[0])
            except (ValueError, IndexError):
                pid = None
            if pid and _alive(pid):
                raise Stop("locked", f"같은 주차의 실행기가 이미 돌고 있습니다(PID {pid}, {self.path})")
        self.path.write_text(f"{os.getpid()} {now()}\n")
        return self

    def __exit__(self, *a):
        try:
            if self.path.read_text().split()[0] == str(os.getpid()):
                self.path.unlink()
        except (OSError, IndexError):
            pass


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Runner:
    def __init__(self, root, issue_week, weeks=1, local=None, out=print, call=None, force=False, data_root=None):
        self.root = Path(root)
        self.week, self.weeks, self.force = issue_week, weeks, force
        self.local = local if local is not None else load_local(root)
        self.out = out
        self.st = load_settings(self.root)
        self.data_root = Path(data_root or self.local.get("data_root") or self.root)
        self.call = call or self._call
        self.work = Path(self.st.work_dir(issue_week))
        self.state_path = self.work / "runner-state.json"
        self.state = self._load_state()
        self.unavailable_providers = {}

    # 상태 -------------------------------------------------------------------------------

    def _load_state(self):
        if self.state_path.exists():
            s = json.loads(self.state_path.read_text(encoding="utf-8"))
            if s.get("weeks") not in (None, self.weeks):
                raise Stop("stopped", f"이 주차는 --weeks {s['weeks']}로 시작했습니다. 같은 주차를 1주·2주로 섞지 않습니다")
            return s
        return {"issue_week": self.week, "weeks": self.weeks, "created_at": now(), "status": "new", "tasks": {},
                "steps": {}, "package": None, "internal": None, "supplement_loops": 0, "history": []}

    def save(self):
        self.state["updated_at"] = now()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def note(self, step, status, detail=""):
        self.state["steps"][step] = {"status": status, "at": now(), "detail": detail}
        self.state["history"].append({"at": now(), "step": step, "status": status, "detail": detail})
        self.save()
        self.out(f"[{step}] {status}" + (f" — {detail}" if detail else ""))

    # 명령 실행 ---------------------------------------------------------------------------

    def _call(self, argv):
        p = subprocess.run([sys.executable, "-m"] + argv, cwd=str(self.root), capture_output=True, text=True, encoding="utf-8")
        return p.returncode, (p.stdout or "") + (p.stderr or "")

    def collector(self, *args):
        wk = ["--issue-week", self.week] + (["--weeks", "2"] if self.weeks == 2 else [])
        return self.call(["collector", "--root", str(self.root), args[0]] + wk + list(args[1:]))

    def internal(self, *args):
        return self.call(["internal", args[0], "--data-root", str(self.data_root)] + list(args[1:]))

    # 1부: 탐색 ---------------------------------------------------------------------------

    def provider(self, agent):
        conf = (self.local.get("providers") or {}).get(agent)
        return providers.build(agent, conf)

    def task_rows(self, resurvey=False, topics=None):
        start, end = weekly_window(self.week, self.weeks)
        scopes = discovery.candidate_scopes(self.st, self.week, start, end)
        _, logs = load_candidate_files(self.st.candidates_dir(self.week), scopes)
        return discovery.evaluate_tasks(self.st, self.week, logs, self.st.candidates_dir(self.week), resurvey, topics)

    def save_search_attempt(self, path, prompt, text):
        entry = discovery.load_manifest(self.st, self.week).get(prompt.name, {})
        generated_at = entry.get("generated_at")
        start, end = weekly_window(self.week, self.weeks)
        scope = candidate_scope(prompt, self.week, start, end, generated_at)
        timestamp = datetime.fromisoformat(generated_at).timestamp() if generated_at else prompt.stat().st_mtime
        save_candidate_attempt(path, text, scope, timestamp)

    def search(self, resurvey=False, topics=None):
        """완료되지 않은 탐색 작업만 제공자로 돌린다. 수동 제공자 작업이 남으면 대기(Stop)."""
        max_att = int(self.local.get("max_attempts", 2))
        prompts = self.work / "prompts"
        manual = []
        retry_until = {}
        for _ in range(max_att):
            rows = [r for r in self.task_rows(resurvey, topics) if r["status"] not in discovery.DONE]
            if not rows:
                break
            progressed = False
            for r in rows:
                key = f"{r['agent']}-{'resurvey-' if resurvey else ''}{r['topic']}"
                t = self.state["tasks"].setdefault(key, {"attempts": 0, "status": None})
                if t.get("prompt_sha256") != r["prompt_sha256"]:
                    t["attempts"] = 0
                t.update(status=r["status"], reason=r["reason"], prompt_sha256=r["prompt_sha256"])
                agent = r["agent"]
                if agent in self.unavailable_providers:
                    continue
                try:
                    prov = self.provider(agent)
                except providers.ProviderError as e:
                    self.unavailable_providers[agent] = str(e)
                    continue
                if prov.kind == "manual":
                    if key not in manual:
                        manual.append(key)
                    continue
                if t["attempts"] >= max_att:
                    continue
                pf = prompts / f"{'resurvey-' if resurvey else ''}{r['topic']}.txt"
                if key in retry_until:
                    remaining = retry_until[key] - time.monotonic()
                    if remaining <= 0:
                        continue
                    if isinstance(prov, providers.Command):
                        prov.timeout = min(prov.timeout, remaining)
                t["attempts"] += 1
                try:
                    request = pf
                    if r["status"] == "partial":
                        request = prompts / f"retry-{key}.txt"
                        detail = {"오류 항목 번호": r["invalid_positions"], "빠진 기업": r["missing_companies"],
                                  "빠진 검색": r["missing_searches"]}
                        request.write_text(pf.read_text(encoding="utf-8") + "\n재탐색은 아래 누락 범위만 수행하세요.\n"
                                           + json.dumps(detail, ensure_ascii=False), encoding="utf-8")
                    text = prov.search(request.read_text(encoding="utf-8"), request)
                except providers.ProviderError as e:
                    if isinstance(e, providers.TemporaryProviderError):
                        retry_until.setdefault(key, time.monotonic() + float(self.local.get("search_retry_window_sec", 300)))
                        progressed = True
                    else:
                        self.unavailable_providers[agent] = str(e)
                    t.update(status="failed", last_provider_error=str(e)[:300])
                    self.save()
                    continue
                dest = self.st.candidates_dir(self.week) / f"{key}.json"
                self.save_search_attempt(dest, pf, text)
                t.pop("last_provider_error", None)
                t["saved_at"] = now()
                progressed = True
                self.save()
            if not progressed:
                break
        rows = self.task_rows(resurvey, topics)
        for r in rows:
            key = f"{r['agent']}-{'resurvey-' if resurvey else ''}{r['topic']}"
            self.state["tasks"].setdefault(key, {"attempts": 0}).update(status=r["status"], reason=r["reason"])
        self.save()
        pending = [f"{r['agent']}-{'resurvey-' if resurvey else ''}{r['topic']}" for r in rows if r["status"] not in discovery.DONE]
        unavailable = {r["agent"] for r in rows if r["status"] not in discovery.DONE} & self.unavailable_providers.keys()
        if unavailable:
            self.note("provider", "unavailable", "; ".join(self.unavailable_providers[a] for a in sorted(unavailable)))
        if pending and manual:
            raise Stop("wait_search", "탐색 결과 대기(수동): " + ", ".join(pending)
                       + f"\n프롬프트: {prompts}  저장: {self.st.candidates_dir(self.week)}/{{모델}}-{{주제}}.json"
                       + "\n(앱에 한 번에 넣으려면 python tools/combine_prompts.py combine --issue-week " + self.week + ")")
        return pending

    def collect(self):
        rc, log = self.collector("run", *(["--force"] if self.force else []))
        if rc not in (0, 1):
            raise Stop("stopped", f"collector run 실패(종료 코드 {rc})\n{log[-800:]}")
        rev = self.latest_revision()
        res = discovery.load(self.st, self.week, rev)
        self.note("run", "done", f"r{rev} · 탐색 완료 검사 {'통과' if res and res['ok'] else '미통과'}")
        return rev, res

    def latest_revision(self):
        out = Path(self.st.out_dir(self.week))
        revs = [int(p.stem.rsplit("-r", 1)[1]) for p in out.glob(f"*-merged-r*.json")]
        return max(revs) if revs else 0

    def part1(self, approve_reason=None):
        if not (self.work / "registry-status.json").exists():
            rc, log = self.collector("registry")
            self.note("registry", "done" if rc == 0 else "failed", log.strip().splitlines()[-1] if log.strip() else "")
        rc, log = self.collector("prompt")
        if rc != 0:
            raise Stop("stopped", f"collector prompt 실패\n{log[-800:]}")
        self.note("prompt", "done")
        missing = self.search()
        rev, res = self.collect()
        if res and res["missing"] and missing != res["missing"]:
            self.search()             # 수집 결과로 실패가 드러난 작업(잘린 답 등)만 다시
            rev, res = self.collect()
        rs = (res or {}).get("resurvey") or {}
        if rs.get("needed") and not rs.get("done"):
            # 재조사(사외 전체 진행·자동 실행은 묻지 않고 1회): 재조사 프롬프트 → 미완료 주제만 탐색 → 다시 수집
            if not rs.get("requested_topics"):
                rc, log = self.collector("prompt", "--resurvey")
                if rc != 0:
                    raise Stop("stopped", f"collector prompt --resurvey 실패\n{log[-800:]}")
                self.note("resurvey-prompt", "done", "; ".join(r["code"] for r in rs.get("reasons") or []))
            self.search(resurvey=True, topics=discovery.requested_resurvey_topics(self.st, self.week))
            rev, res = self.collect()
        passed, res, approval, why = discovery.gate(self.st, self.week, rev)
        if not passed and not approve_reason:
            review = self.limited_review(rev, why)
            raise Stop("wait_approval", f"제한 검토 목록: {review}\n탐색 완료 검사 미통과 — 빠진 탐색을 채우거나 운영자 승인이 필요합니다:\n" + "\n".join(why)
                       + f"\n승인하려면: python -m runner weekly --issue-week {self.week} --approve-incomplete \"사유\"")
        args = ["package"] + (["--approve-incomplete", approve_reason] if not passed else [])
        if self.local.get("mode", "external_full") == "collect_only":
            args.append("--send")
        rc, log = self.collector(*args)
        if rc != 0:
            raise Stop("stopped", f"collector package 실패(종료 코드 {rc})\n{log[-800:]}")
        self.pin_package(rev)
        self.note("package", "done", f"r{rev}" + (" · 사내로 발송" if "--send" in args else ""))
        return rev

    def limited_review(self, rev, reasons):
        """검사 미통과 시 사외 수집 자료의 목록만 저장한다. 전달 패키지와 분리한다."""
        out = Path(self.st.out_dir(self.week))
        merged = json.loads((out / file_name(self.week, "merged", rev)).read_text(encoding="utf-8"))
        rows = [{key: rec.get(key) for key in ("doc_id", "title", "source_url")}
                for rec in merged["records"] if rec["status"] == "complete"]
        dest = self.work / f"limited-review-r{rev}.json"
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps({"status": "review_only", "issue_week": self.week, "revision": rev,
                                   "blocking": reasons, "complete": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(dest)
        return dest

    def package_dir(self):
        return Path(self.st.out_dir(self.week)) / "package"

    def manifest_path(self, rev):
        return self.package_dir() / file_name(self.week, "manifest", rev)

    def pin_package(self, rev):
        self.state["package"] = {"revision": rev, "manifest_sha256": sha_file(self.manifest_path(rev)), "at": now()}
        self.save()

    def check_pin(self):
        pin = self.state.get("package")
        if not pin:
            return
        rev = self.latest_revision()
        mf = self.manifest_path(pin["revision"])
        if rev != pin["revision"] or not mf.exists() or sha_file(mf) != pin["manifest_sha256"]:
            raise Stop("stopped", f"사내 단계를 시작한 패키지(r{pin['revision']})가 실행기 밖에서 바뀌었습니다(현재 r{rev}). "
                                  "의도한 변경이면 python -m runner weekly --repin으로 다시 고정하세요")

    # 2부: 사내(사외 전체 진행) -----------------------------------------------------------

    def part2(self):
        prof = self.local.get("profile", "external")
        backend = self.local.get("llm_backend")
        extra = ["--profile", prof] + (["--llm-backend", backend] if backend else [])
        state_file = self.data_root / "review" / f"{self.week}-state.json"
        while True:
            self.check_pin()
            if self.state.get("internal_started") or state_file.exists():
                rc, log = self.internal("resume", "--issue-week", self.week, *extra)
            else:
                rc, log = self.internal("run", "--package", str(self.package_dir()), "--issue-week", self.week, *extra)
                self.state["internal_started"] = True
            self.state["internal"] = {"exit": rc, "at": now(), "tail": log[-600:]}
            self.save()
            if rc == 0:
                self.note("internal", "done", "발송본 생성 완료")
                return
            if rc == 4:
                raise Stop("wait_editor", "편집자 응답 대기(검토 요청). python -m internal status로 보고 "
                                          "python -m internal resume --answer \"응답\"으로 답한 뒤 python -m runner weekly로 이어 갑니다")
            if rc == 3:
                raise Stop("wait_model", "모델 응답 대기(file 백엔드). 요청 파일에 답을 저장한 뒤 python -m runner weekly로 이어 갑니다")
            if rc == 5:
                state = self.read_wait_file(state_file)
                if state.get("issue_week") != self.week:
                    raise Stop("stopped", "보강 대기 상태의 발행 주차가 일치하지 않습니다")
                if state.get("stage") == "S2X":
                    self.supplement()
                elif state.get("stage") == "S6M" and prof == state.get("profile") == "external":
                    self.collect_media(state)
                else:
                    raise Stop("stopped", "자동 보강이 허용된 편집 단계와 실행 환경을 확인하세요")
                continue
            raise Stop("stopped", f"사내 단계 중단(종료 코드 {rc})\n{log[-800:]}")

    @staticmethod
    def read_wait_file(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        raise Stop("stopped", f"보강 대기 파일을 확인하세요: {path}")

    def collect_media(self, state):
        """S6M은 새 검색 없이 기존 수집기의 이미지 대상 목록만 사용한다."""
        if "media" in self.state["steps"]:
            raise Stop("stopped", "이미지 수집 후에도 S6M 대기 중입니다. 패키지 반영 상태를 확인하세요")
        path = self.work / "manual" / "media-docs.json"
        if path.resolve() != (self.data_root / "work" / self.week / "manual" / path.name).resolve():
            raise Stop("stopped", "편집기와 수집기의 이미지 대상 경로가 다릅니다")
        request = self.read_wait_file(path)
        media = state.get("media")
        docs = request.get("doc_ids")
        if (not isinstance(media, dict) or media.get("status") != "waiting"
                or media.get("revision") != self.state["package"]["revision"]
                or request.get("week") != self.week or not isinstance(docs, list) or not docs
                or not all(isinstance(d, str) and d.strip() for d in docs) or docs != media.get("docs")):
            raise Stop("stopped", "S6M 대기 상태와 이미지 수집 대상 또는 패키지 버전을 확인하세요")
        self.repackage("media")

    def supplement(self):
        """S2X 보강 수집 1회: 보강 프롬프트 → 제공자 탐색 → 수집 → 패키징 → (사내 resume는 호출한 쪽에서)."""
        if self.state["supplement_loops"] >= 1:
            raise Stop("stopped", "보강 수집을 이미 한 번 했는데 다시 보강 대기입니다. 처리 근거가 없는 대상을 확인하거나 "
                                  "python -m internal resume --skip-supplement \"사유\"로 넘기세요")
        rc, log = self.collector("prompt", "--supplement")
        if rc != 0:
            raise Stop("stopped", f"collector prompt --supplement 실패\n{log[-800:]}")
        pf = self.work / "prompts" / "supplement.txt"
        start, end = weekly_window(self.week, self.weeks)
        scopes = discovery.candidate_scopes(self.st, self.week, start, end)
        _, logs = load_candidate_files(self.st.candidates_dir(self.week), scopes)
        answered = {row["file"] for row in logs if row.get("topic") == "보강"
                    and not row.get("error") and not row.get("stale_attempt")}
        waiting = []
        for agent in discovery.required_agents(self.st):
            prov = self.provider(agent)
            dest = self.st.candidates_dir(self.week) / f"{agent}-supplement.json"
            if dest.name in answered and dest.stat().st_mtime >= pf.stat().st_mtime:
                continue
            if prov.kind == "manual":
                waiting.append(agent)
                continue
            try:
                self.save_search_attempt(dest, pf, prov.search(pf.read_text(encoding="utf-8"), pf))
            except providers.ProviderError as e:
                self.out(f"보강 탐색 실패: {e}")
        if waiting:
            raise Stop("wait_search", f"보강 탐색 결과 대기(수동): {', '.join(waiting)} — {pf}의 답을 "
                                      f"{self.st.candidates_dir(self.week)}/{{모델}}-supplement.json에 저장")
        self.repackage("supplement")

    def repackage(self, step):
        previous = self.state["package"]["revision"]
        rev, _ = self.collect()
        if rev <= previous:
            raise Stop("stopped", "보강 수집 후 새 revision이 생성되지 않았습니다")
        passed, _, _, why = discovery.gate(self.st, self.week, rev)
        if not passed:      # 승인은 사람이 한다(실행기가 사유를 지어내지 않는다)
            raise Stop("wait_approval", "보강 뒤 revision이 탐색 완료 검사를 통과하지 못했습니다:\n" + "\n".join(why)
                       + f"\n승인: python -m collector package --issue-week {self.week} --approve-incomplete \"사유\" 뒤 python -m runner weekly --repin")
        rc, log = self.collector("package")
        if rc != 0:
            raise Stop("stopped", f"보강 뒤 package 실패\n{log[-800:]}")
        self.pin_package(rev)
        if step == "supplement":
            self.state["supplement_loops"] += 1
        self.note(step, "done", f"r{rev}")

    # 진입점 ----------------------------------------------------------------------------

    def request(self):
        start, end = weekly_window(self.week, self.weeks)
        self.out(f"{self.week} · {start.isoformat()} 이상 {end.isoformat()} 미만")
        try:
            with Lock(self.work / "runner.lock"):
                self.state = self._load_state()
                self.state.update(window_start=start.isoformat(), window_end=end.isoformat())
                if datetime.now(KST) < start:
                    raise Stop("stopped", "수집 기간 시작 전입니다")
                if datetime.now(KST) < end:
                    if not self.state.get("precollected"):
                        for command in ("registry", "prompt"):
                            rc, output = self.collector(command)
                            if rc:
                                raise Stop("stopped", output[-500:])
                        self.search()
                        rc, output = self.collector("run", "--preliminary")
                        if rc not in (0, 1):
                            raise Stop("stopped", output[-500:])
                        self.state["precollected"] = True
                    self.note("preliminary", "done", "기간 종료 후 같은 호로 최종 수집")
                    return 0
                self.save()
        except Stop as exc:
            self.out(exc.message)
            return EXIT[exc.status]
        return self.weekly()

    def weekly(self, approve_reason=None, repin=False):
        try:
            with Lock(self.work / "runner.lock"):
                if repin and self.state.get("package"):
                    self.pin_package(self.latest_revision())
                if self.state.get("precollected") and not self.state.get("final_started"):
                    if datetime.now(KST) < weekly_window(self.week, self.weeks)[1]:
                        raise Stop("stopped", "기간 종료 전입니다")
                    rc, output = self.collector("registry")
                    if rc:
                        raise Stop("stopped", output[-500:])
                    manifest = discovery.manifest_path(self.st, self.week)
                    if manifest.exists():
                        manifest.replace(manifest.with_name("preliminary-manifest.json"))
                    self.state.update(tasks={}, package=None, final_started=True)
                    self.save()
                if not self.state.get("package"):
                    self.part1(approve_reason)
                if self.local.get("mode", "external_full") != "collect_only":
                    self.part2()
                self.state.update(status="done", waiting=None)
                self.save()
                return EXIT["done"]
        except Stop as s:
            if s.status != "locked":        # 다른 실행의 상태를 덮어쓰지 않는다
                self.state["status"] = s.status
                self.state["waiting"] = s.message
                self.save()
            self.out(f"[대기·중단] {s.message}")
            return EXIT[s.status]

    def publish(self, resend=False, dry_run=False):
        """화요일 07시 발행: 최종 발송 확인(R3 → S8 완료)을 거친 발송본만, 한 번만 보낸다(runner.local.yaml publish 설정이 있을 때)."""
        try:
            lock = Lock(self.work / "runner.lock").__enter__()
        except Stop as s:
            self.out(f"[대기·중단] {s.message}")
            return EXIT[s.status]
        try:
            return self._publish(resend, dry_run)
        finally:
            lock.__exit__()

    def _publish(self, resend, dry_run):
        st_file = self.data_root / "review" / f"{self.week}-state.json"
        stage = json.loads(st_file.read_text(encoding="utf-8")).get("stage") if st_file.exists() else None
        if stage != "DONE":
            self.out(f"[발행] 최종 발송 확인이 끝나지 않았습니다(사내 단계 {stage or '없음'}). 보내지 않습니다")
            return EXIT["wait_editor"]
        d = self.data_root / "out_internal" / self.week
        eml = d / "newsletter.eml"
        rec_path = d / "published.json"
        if rec_path.exists() and not resend:
            self.out(f"[발행] 이미 보냈습니다({rec_path}). 다시 보내려면 --resend")
            return EXIT["done"]
        if not eml.exists():
            self.out(f"[발행] 발송본이 없습니다({eml})")
            return EXIT["stopped"]
        conf = self.local.get("publish") or {}
        if not conf.get("enabled") or not conf.get("to_addrs"):
            self.out(f"[발행] 자동 발송이 꺼져 있습니다(runner.local.yaml publish). 발송본: {eml} — 사용자가 열어 보냅니다")
            return EXIT["done"]
        from .publish import send_newsletter
        rec = send_newsletter(self.root, eml, conf, dry_run=dry_run, out=self.out)
        if rec and not dry_run:
            rec_path.write_text(json.dumps(dict(rec, issue_week=self.week), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            self.state["published"] = rec
            self.save()
        return EXIT["done"]
